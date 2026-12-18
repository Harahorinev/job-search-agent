"""Conservative deterministic prefilter; never deletes vacancies or changes status."""
import re

FRONT = re.compile(r"front[ -]?end|фронт[ -]?енд|фронтенд|react|next\.js|typescript|javascript|веб[ -]?разработ|разработчик интерфейс", re.I)
AI = re.compile(r"\b(?:ai|ml|llm|rag|nlp)\b|machine learning|deep learning|data scientist|машинн\w* обучен|искусственн\w* интеллект|нейросет|генеративн\w* (?:ии|модел)|\bии\b", re.I)
NON_ENGINEERING = re.compile(r"\b(?:product manager|growth manager|engineering manager|project manager|creative strategist|creative specialist|relationship manager|vip lead|(?:lifecycle )?crm lead|business analyst|data analyst|security analyst|security researcher|cto|head of frontend|head of ui)\b|(?:продакт|продукт|бизнес)[ -]?(?:менеджер|аналитик)|менеджер продукта|аналитик(?: данных| ai| ии)|менеджер проектов|руководител\w* проектов|инженер данных|дата[ -]инженер|application security аналитик|архитектор|\b(?:data engineer|data scientist)\b", re.I)
OFF_TRACK = re.compile(r"\b(?:devops|sre|qa|tester|test automation|tessa|1с|1c)\b|тестиров|системн\w* администрат", re.I)
JUNIOR = re.compile(r"\b(?:junior|intern|internship|trainee)\b|стаж[её]р|стажировк|младш\w* разработ", re.I)
MIXED_LEVEL = re.compile(r"\b(?:middle|senior|lead)\b|средн\w* уровень|старш|ведущ", re.I)
GENERIC = re.compile(r"разработчик|инженер|developer|engineer|программист", re.I)
REMOTE = re.compile(r"удал[её]н|\bremote\b|дистанционн", re.I)
OFFICE_ONLY = re.compile(r"только в офисе|без удал[её]н|не предусмотрена удал[её]н|office only|on[ -]?site only", re.I)


def exclusion(job, config):
    title = str(job.get("title") or "")
    description = str(job.get("description") or "")
    track = job.get("track")
    from candidate_mode import enabled, role_focus
    unified = enabled(config)
    if str(job.get("id") or "").startswith(("greenhouse:","lever:","ashby:")) and description.startswith("Источник ATS: вакансия не входит в последнюю полную подходящую выдачу."):
        return "not_in_current_board"
    if JUNIOR.search(title) and not MIXED_LEVEL.search(title):
        return "junior"
    if OFF_TRACK.search(title) or NON_ENGINEERING.search(title):
        return "off_track"
    if re.search(r"\bTS\s*/\s*SCI\b", title, re.I) and config.get("us_security_clearance") is not True:
        return "security_clearance"
    if unified:
        if str(job.get("id") or "").startswith("wwr:"):
            return "retired_frontend_source"
        incomplete = not description.strip() or (str(job.get("id") or "").startswith("habr:") and not any(m in description for m in ("Описание уточнено пользователем:", "Описание получено из публичной карточки:")))
        if not role_focus(title,description):
            # Keep genuinely unknown mail leads available for manual clarification.
            if not (incomplete and not FRONT.search(title) and (GENERIC.search(title) or title.startswith(("HH #","getmatch #")))):
                return "missing_ai_focus"
        elif not incomplete and track!="ai":
            return "needs_profile_reclassification"
    if not unified and track == "frontend" and AI.search(title) and not FRONT.search(title):
        return "off_track"
    if not unified and track == "ai" and FRONT.search(title) and not AI.search(title):
        return "off_track"
    if str(job.get("id") or "").startswith("wwr:") and not FRONT.search(title) and not GENERIC.search(title):
        return "missing_frontend_focus"
    if not unified and GENERIC.search(title):
        if track == "frontend" and not FRONT.search(title) and not FRONT.search(description):
            return "missing_frontend_focus"
        if track == "ai" and not AI.search(title):
            if not AI.search(description) or re.search(r"\bWMS\b|складск\w* (?:систем|логистик)", description, re.I):
                return "missing_ai_focus"
    # Salary maximum is a hard ceiling only if supplied in rubles. A lower bound
    # alone, unknown currency, and foreign annual salaries must not be compared.
    minimum = int(config.get("min_salary_rub", 150000))
    currency = str(job.get("currency") or "").upper()
    maximum = job.get("salary_to")
    if currency in ("RUR", "RUB") and maximum is not None and 0 < maximum < minimum:
        return "salary_below_minimum"
    # Geography is opt-in. Never infer that unknown location means on-site.
    city = str(config.get("preferred_city") or "").strip().casefold()
    region = re.search(r"(?im)^Регион:\s*([^\n]+)", description)
    if city and region and city not in region.group(1).casefold() and OFFICE_ONLY.search(description):
        return "onsite_other_region"
    return None
