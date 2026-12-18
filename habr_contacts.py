"""Find review-only recruitment contact suggestions on permitted Habr pages."""
import re
import time
from html.parser import HTMLParser
from urllib.parse import urlsplit

import habr_details as habr
from application_pack import eligible_job
from application_channels import EMAIL, DENIED
from outgoing import contacts, EMAIL as PUBLISHED_EMAIL
from sources import plain, ensure_source_tables

RECRUIT = re.compile(r"^(?:job(?:s)?|hr|career(?:s)?|recruit(?:ment|ing)?|talent|vacanc(?:y|ies))(?:[._+-]|$)", re.I)
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
BLOCKS = {"div", "p", "li", "br", "section", "address"} | HEADINGS


def normalized(value):
    return " ".join((value or "").split()).casefold()


def company_url(href):
    if not isinstance(href, str):
        return None
    try:
        p = urlsplit(href)
        if p.netloc and (p.scheme != "https" or p.netloc != "career.habr.com"):
            return None
        if p.scheme and (p.scheme != "https" or not p.netloc):
            return None
        if re.fullmatch(r"/companies/[A-Za-z0-9_-]+/?", p.path):
            return habr.ROOT + p.path.rstrip("/")
    except ValueError:
        pass
    return None


class Page(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.hidden = None
        self.heading = None
        self.heading_parts = []
        self.names = []
        self.contact_section = False
        self.contact_parts = []
        self.link = None
        self.link_parts = []
        self.links = []
        self.feed(raw.decode("utf-8-sig"))
        self.close()

    def handle_starttag(self, tag, attrs):
        if self.hidden:
            return
        if tag in {"script", "style", "template", "noscript"}:
            self.hidden = tag
            return
        if tag in HEADINGS:
            self.heading = tag
            self.heading_parts = []
        if tag == "a":
            self.link = company_url(dict(attrs).get("href", ""))
            self.link_parts = []
        if self.contact_section and tag in BLOCKS:
            self.contact_parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden:
                self.hidden = None
            return
        if self.heading == tag:
            label = "".join(self.heading_parts)
            if tag == "h1":
                self.names.append(label)
            self.contact_section = normalized(label) in {"контакты", "contacts", "контактная информация", "contact information"}
            self.heading = None
        if tag == "a" and self.link:
            self.links.append((self.link, "".join(self.link_parts)))
            self.link = None
        if self.contact_section and tag in BLOCKS:
            self.contact_parts.append("\n")

    def handle_data(self, data):
        if self.hidden:
            return
        if self.heading:
            self.heading_parts.append(data)
        if self.link:
            self.link_parts.append(data)
        if self.contact_section:
            self.contact_parts.append(data)


def vacancy(raw, company):
    parser = habr.JobPostingParser()
    parser.feed(raw.decode("utf-8-sig"))
    jobs = [job for doc in parser.documents for job in habr.postings(doc)]
    if len(jobs) != 1:
        raise ValueError("Не удалось подтвердить карточку вакансии")
    item = jobs[0]
    org = item.get("hiringOrganization")
    if not isinstance(org, dict) or normalized(plain(org.get("name"))) != normalized(company):
        raise ValueError("Компания в карточке не совпадает с локальной записью")
    page = Page(raw)
    exact = {url for url, label in page.links if normalized(label) == normalized(company)}
    all_links = {url for url, _ in page.links}
    choices = exact or all_links
    profile = next(iter(choices)) if len(choices) == 1 else None
    return plain(item.get("description")), profile


def profile_candidates(raw, company, url):
    page = Page(raw)
    if {normalized(name) for name in page.names} != {normalized(company)}:
        raise ValueError("Не удалось подтвердить название компании в профиле")
    # Restrict generic recruitment addresses to the published Contacts section.
    # An address is a suggestion, not proof that PDF is accepted for this role.
    contact_text = "".join(page.contact_parts)
    found = {}
    for match in PUBLISHED_EMAIL.finditer(contact_text):
        address = match.group()
        local = address.split("@", 1)[0]
        if EMAIL.fullmatch(address) and RECRUIT.match(local) and not DENIED.match(local):
            found[address.casefold()] = {"recipient": address, "evidence": address, "source_url": url,
                                         "scope": "company"}
    return list(found.values())[:10]


def discover(db, config, job_id):
    if config.get("habr_public_details_allowed") is not True:
        raise ValueError("Поиск выключен: habr_public_details_allowed. Включайте только при наличии разрешения сайта")
    job = eligible_job(db, job_id)
    if not re.fullmatch(r"habr:\d+", job_id) or job["url"] != habr.ROOT + "/vacancies/" + job_id[5:]:
        raise ValueError("Поиск поддерживает только оригинальные карточки Хабр Карьеры")
    if not (job["company"] or "").strip():
        raise ValueError("Сначала уточните компанию")
    ensure_source_tables(db)
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT max(attempted) FROM source_runs WHERE source IN ('habr_contacts','habr_details')").fetchone()
        now = time.time()
        if row[0] is not None and now - row[0] < 60:
            raise ValueError("Подождите минуту между запросами к Хабр Карьере")
        db.execute("INSERT INTO source_runs VALUES ('habr_contacts',?) ON CONFLICT(source) DO UPDATE SET attempted=excluded.attempted", (now,))
    try:
        return _search(job)
    finally:
        # Keep a cooldown after completion, including slow/failed requests.
        with db:
            db.execute("UPDATE source_runs SET attempted=? WHERE source='habr_contacts'", (time.time(),))


def _search(job):
    policy = habr.robots()
    delay = max(5, policy.crawl_delay(habr.UA) or 0)
    rate = policy.request_rate(habr.UA)
    if rate and rate.requests:
        delay = max(delay, rate.seconds / rate.requests)
    if delay > 60:
        raise ValueError("Разрешённая частота запросов слишком низкая для интерактивного поиска")

    def read(url):
        if not policy.can_fetch(habr.UA, url):
            raise ValueError("robots.txt запрещает запрашивать эту страницу")
        time.sleep(delay)
        return habr.fetch(url)

    description, profile = vacancy(read(job["url"]), job["company"])
    direct = [{**item, "source_url": job["url"], "scope": "vacancy"} for item in contacts(description)]
    if direct:
        return {"suggestions": direct[:10]}
    if not profile:
        return {"suggestions": []}
    return {"suggestions": profile_candidates(read(profile), job["company"], profile)}
