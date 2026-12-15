"""Import only direct vacancy links from user-selected mail; send approved email via Gmail."""
import email
import imaplib
import os
import re
import smtplib
import ssl
from email import policy
from email.message import EmailMessage
from email.utils import make_msgid
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

URL_RE = re.compile(r'https?://[^\s<>"\']+')


def hh_id(url):
    try:
        p = urlsplit(url)
        host = p.hostname or ''
        if p.scheme != 'https' or p.username or p.password or not (host == 'hh.ru' or host.endswith('.hh.ru')):
            return None
        m = re.fullmatch(r'/vacancy/(\d+)/?', p.path)
        return m.group(1) if m else None
    except ValueError:
        return None


def vacancy_ref(url):
    """Recognize direct supported vacancy links, never resolve tracking redirects."""
    ident = hh_id(url)
    if ident:
        return "hh:"+ident, "https://hh.ru/vacancy/"+ident
    try:
        p = urlsplit(url)
        m = re.fullmatch(r"/vacancies/(\d+)(?:-[a-zA-Z0-9-]+)?/?", p.path)
        if p.scheme == "https" and p.netloc == "getmatch.ru" and m:
            return "getmatch:"+m.group(1), "https://getmatch.ru"+p.path.rstrip("/")
    except ValueError:
        pass
    return None


class Links(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.current = None
        self.links = []
    def handle_starttag(self, tag, attrs):
        if tag == 'a':
            self.current = [dict(attrs).get('href', ''), []]
    def handle_data(self, data):
        if self.current:
            self.current[1].append(data)
    def handle_endtag(self, tag):
        if tag == 'a' and self.current:
            url, parts = self.current
            self.links.append((url, ' '.join(' '.join(parts).split())))
            self.current = None


def extract_jobs(raw):
    msg = email.message_from_bytes(raw, policy=policy.default)
    candidates = {}
    for part in msg.walk():
        if part.get_content_disposition() == 'attachment' or part.get_content_type() not in ('text/plain', 'text/html'):
            continue
        content = part.get_content()
        if not isinstance(content, str):
            continue
        pairs = []
        if part.get_content_type() == 'text/html':
            parser = Links(); parser.feed(content); pairs = parser.links
        else:
            pairs = [(url.rstrip('.,;)'), '') for url in URL_RE.findall(content)]
        for url, label in pairs:
            ref = vacancy_ref(url)
            if not ref:
                continue
            ident, canonical = ref
            if len(label) < 4 or label.lower() in ('откликнуться', 'посмотреть', 'подробнее', 'вакансия', 'перейти', 'смотреть вакансию', 'view job', 'apply', 'подробнее о вакансии', 'открыть вакансию') or label.startswith('http'):
                label = ''
            if ident not in candidates or (label and not candidates[ident]['title']):
                candidates[ident] = dict(id=ident, title=label[:300], url=canonical, company='', description='')
    return [dict(j, title=j['title'] or ('HH' if j['id'].startswith('hh:') else 'getmatch')+' #'+j['id'].split(':')[1]+' (уточнить название)') for j in candidates.values()]


def credentials():
    # Explicit environment variables take precedence; never execute .env as shell code.
    from local_env import load_mail_env
    load_mail_env(Path(__file__).resolve().parent / '.env')
    user = os.environ.get('GMAIL_USER', '').strip()
    password = os.environ.get('GMAIL_APP_PASSWORD', '').replace(' ', '')
    if not user or not password:
        raise ValueError('Укажите GMAIL_USER и GMAIL_APP_PASSWORD в окружении. Обычный пароль Google не используйте.')
    return user, password


def read_gmail(label, limit):
    user, password = credentials()
    # Quote mailbox name, forbid CR/LF and avoid arbitrary IMAP syntax.
    if not re.fullmatch(r'[A-Za-z0-9_ /-]{1,80}', label):
        raise ValueError('Используйте имя ярлыка латиницей, например JobAgent')
    with imaplib.IMAP4_SSL('imap.gmail.com', ssl_context=ssl.create_default_context(), timeout=25) as client:
        client.login(user, password)
        status, _ = client.select('"'+label+'"', readonly=True)
        if status != 'OK':
            raise ValueError('Не удалось открыть выбранный ярлык Gmail')
        status, data = client.uid('search', None, 'ALL')
        if status != 'OK':
            raise ValueError('Ошибка поиска IMAP')
        for uid in reversed(data[0].split()[-limit:]):
            status, data = client.uid('fetch', uid, '(BODY.PEEK[])')
            if status != 'OK':
                raise ValueError('Ошибка чтения IMAP')
            for item in data:
                if isinstance(item, tuple) and isinstance(item[1], bytes):
                    yield item[1]


def build_message(sender, recipient, subject, body, resume):
    if not re.fullmatch(r'[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+', recipient):
        raise ValueError('Нужен один проверенный email работодателя')
    path = Path(resume)
    if path.suffix.lower() != '.pdf' or not path.is_file() or path.stat().st_size > 15*1024*1024:
        raise ValueError('Нужен существующий PDF резюме до 15 МБ')
    data = path.read_bytes()
    if not data.startswith(b'%PDF-'):
        raise ValueError('Файл не похож на PDF')
    if not body.strip():
        raise ValueError('Письмо пустое')
    msg = EmailMessage(); msg['From'] = sender; msg['To'] = recipient
    msg['Subject'] = subject; msg['Message-ID'] = make_msgid(); msg.set_content(body)
    msg.add_attachment(data, maintype='application', subtype='pdf', filename=path.name)
    return msg


def deliver(msg, password):
    with smtplib.SMTP_SSL('smtp.gmail.com', 465, timeout=30, context=ssl.create_default_context()) as server:
        server.login(str(msg['From']), password)
        refused = server.send_message(msg)
        if refused:
            raise RuntimeError('SMTP сообщил об отказе получателю')
        # QUIT failure after successful DATA is conservatively handled by caller.
