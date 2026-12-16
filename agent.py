"""Local job search assistant; direct email only after explicit approval."""
import argparse
import csv
import json
import os
import re
import sqlite3
import sys
import webbrowser
import imaplib
import smtplib
from mail_adapter import extract_jobs, read_gmail, credentials, build_message, deliver, hh_id
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parent
STATUSES = ('new','review','draft','applied','rejected','interview','offer','skipped')
FIELDS = ('id','title','company','url','description','salary_from','salary_to','currency','gross','track','score','matches','status','letter')

def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute('''CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, title TEXT NOT NULL, company TEXT, url TEXT, description TEXT, salary_from INTEGER, salary_to INTEGER, currency TEXT, gross INTEGER, track TEXT, score INTEGER, matches TEXT, status TEXT DEFAULT 'new', letter TEXT DEFAULT '')''')
    db.execute('''CREATE TABLE IF NOT EXISTS history (id INTEGER PRIMARY KEY, job_id TEXT, status TEXT, note TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP)''')
    db.execute("""CREATE TABLE IF NOT EXISTS email_outbox (job_id TEXT PRIMARY KEY, recipient TEXT NOT NULL, message_id TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    return db

def terms(text, skills):
    return [s for s in skills if re.search(r'(?<![\w])'+re.escape(s)+r'(?![\w])', text, re.I)]

def score_job(job, config):
    from candidate_mode import enabled, role_focus
    title = job['title']
    if enabled(config) and not role_focus(title,job.get('description') or ''):
        return 0, 'unknown', []
    if title.startswith(('HH #','getmatch #')):
        return 0, 'unknown', []
    text = title+' '+(job.get('description') or '')
    candidates = []
    for track, profile in config['tracks'].items():
        matches = terms(text, profile['skills'])
        title_match = bool(terms(title, profile['titles']))
        score = (35 if title_match else 0)+round(55*len(matches)/max(1,len(profile['skills'])))
        if job.get('currency') == 'RUR' and job.get('gross') in (False,0) and job.get('salary_from') is not None and job['salary_from'] >= config['salary_target']:
            score += 10
        candidates.append((score, track, matches))
    if enabled(config):
        return max(candidates,key=lambda x:x[0])
    if str(job.get('id','')).startswith('wwr:'):
        for candidate in candidates:
            if candidate[1] == 'frontend':
                return candidate
    if str(job.get('id','')).startswith('habr:'):
        from eligibility import FRONT, AI
        front, ai = bool(FRONT.search(title)), bool(AI.search(title))
        if front != ai:
            preferred = 'frontend' if front else 'ai'
            for candidate in candidates:
                if candidate[1] == preferred:
                    return candidate
    return max(candidates, key=lambda x:x[0])

def store(db, job, config):
    if job.get('url') and hh_id(job['url']):
        job = dict(job, id='hh:'+hh_id(job['url']), url='https://hh.ru/vacancy/'+hh_id(job['url']))
    score, track, matches = score_job(job, config)
    vals = [str(job['id']), job['title'], job.get('company',''), job.get('url',''), job.get('description',''), job.get('salary_from'), job.get('salary_to'), job.get('currency'), job.get('gross'), track, score, ', '.join(matches)]
    db.execute('''INSERT INTO jobs (id,title,company,url,description,salary_from,salary_to,currency,gross,track,score,matches) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title, company=excluded.company, url=excluded.url, description=excluded.description, salary_from=excluded.salary_from, salary_to=excluded.salary_to, currency=excluded.currency, gross=excluded.gross, track=excluded.track, score=excluded.score, matches=excluded.matches''', vals)

def hh_search(config, pages):
    token = os.environ.get('HH_ACCESS_TOKEN')
    contact = os.environ.get('HH_APP_CONTACT')
    if not token or not contact:
        raise ValueError('Укажите HH_ACCESS_TOKEN зарегистрированного приложения и HH_APP_CONTACT. При отсутствии разрешения используйте import.')
    headers = {'Authorization': 'Bearer '+token, 'HH-User-Agent': f'PersonalJobAgent/0.1 ({contact})', 'User-Agent':f'PersonalJobAgent/0.1 ({contact})'}
    for query in config['queries']:
        for page in range(pages):
            params = {'text':query,'page':page,'per_page':30,'period':config['period_days'],'order_by':'publication_time'}
            req = Request('https://api.hh.ru/vacancies?'+urlencode(params),headers=headers)
            with urlopen(req, timeout=20) as res:
                data=json.load(res)
            for item in data.get('items',[]):
                salary=item.get('salary') or {}; snippet=item.get('snippet') or {}
                yield dict(id='hh:'+str(item['id']),title=item['name'],company=(item.get('employer') or {}).get('name',''),url=item.get('alternate_url',''),description=re.sub(r'<[^>]+>',' ', ' '.join((snippet.get(k) or '') for k in ('requirement','responsibility'))),salary_from=salary.get('from'),salary_to=salary.get('to'),currency=salary.get('currency'),gross=salary.get('gross'))
            if page+1>=data.get('pages',0): break

def draft_letter(row, config):
    p=config['tracks'][row['track']]
    verified = [s for s in p['verified_skills'] if s in p['skills']]
    matched = terms(row['title']+' '+(row['description'] or ''), verified)
    lines=['Здравствуйте!',f"Меня заинтересовала вакансия «{row['title']}»."]
    if p.get('verified_summary'): lines.append(p['verified_summary'])
    if matched: lines.append('Из требований вакансии могу отметить свой опыт работы с '+', '.join(matched)+'.')
    lines.append('Буду рад обсудить задачи команды и подробнее рассказать о своём опыте.')
    return '\n\n'.join(lines)

def main():
    parser=argparse.ArgumentParser(description='Job Search Agent — локальный MVP')
    parser.add_argument('--db',default=str(ROOT/'jobs.sqlite3'))
    parser.add_argument('--config',default=str(ROOT/'config.json'))
    sub=parser.add_subparsers(dest='cmd',required=True)
    s=sub.add_parser('search'); s.add_argument('--pages',type=int,choices=range(1,6),default=1)
    s=sub.add_parser('import'); s.add_argument('file')
    s=sub.add_parser('list'); s.add_argument('--track',choices=['frontend','ai','unknown']); s.add_argument('--status',choices=STATUSES); s.add_argument('--limit',type=int,default=30)
    s=sub.add_parser('draft'); s.add_argument('id')
    s=sub.add_parser('status'); s.add_argument('id'); s.add_argument('status',choices=STATUSES); s.add_argument('--note',default=''); s.add_argument('--confirmed',action='store_true')
    s=sub.add_parser('export'); s.add_argument('file')
    sub.add_parser('stats')
    s=sub.add_parser('import-mail'); s.add_argument('paths',nargs='+')
    s=sub.add_parser('sync-mail'); s.add_argument('--label',default='JobAgent'); s.add_argument('--limit',type=int,choices=range(1,501),default=100)
    s=sub.add_parser('add-hh'); s.add_argument('url'); s.add_argument('--title',required=True); s.add_argument('--company',default=''); s.add_argument('--description-file')
    s=sub.add_parser('open'); s.add_argument('id')
    s=sub.add_parser('send-email'); s.add_argument('id'); s.add_argument('--to',required=True); s.add_argument('--resume',required=True); s.add_argument('--letter-file',required=True)
    sub.add_parser('outbox')
    s=sub.add_parser('queue'); s.add_argument('--per-track',type=int,choices=range(1,51),default=10); s.add_argument('--min-score',type=int,choices=range(0,101),default=35)
    a=parser.parse_args()
    from candidate_mode import validate, enabled
    cfg=validate(json.loads(Path(a.config).read_text())); db=connect(a.db)
    try:
        if a.cmd in ('import-mail','sync-mail'):
            raws = (Path(p).read_bytes() for p in a.paths) if a.cmd=='import-mail' else read_gmail(a.label,a.limit)
            from leads import import_lead
            counts={"added":0,"updated":0,"duplicates":0}
            for raw in raws:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    for job in extract_jobs(raw):
                        counts[import_lead(db,job,cfg)]+=1
            print(f'Новых вакансий: {counts["added"]}; уточнено названий: {counts["updated"]}. Ссылки требуют проверки; статусы не изменены.')
        elif a.cmd=='add-hh':
            ident=hh_id(a.url)
            if not ident: raise ValueError('Нужна прямая HTTPS-ссылка hh.ru/vacancy/ID')
            old=db.execute('SELECT * FROM jobs WHERE id=?',('hh:'+ident,)).fetchone()
            job=dict(old) if old else {}
            job.update(id='hh:'+ident,url='https://hh.ru/vacancy/'+ident,title=a.title)
            if a.company: job['company']=a.company
            if a.description_file: job['description']=Path(a.description_file).read_text()
            store(db,job,cfg); db.commit(); print('Вакансия сохранена')
        elif a.cmd in ('open','send-email'):
            row=db.execute('SELECT * FROM jobs WHERE id=?',(a.id,)).fetchone()
            if not row: raise ValueError('Вакансия не найдена')
            if a.cmd=='open':
                if not hh_id(row['url'] or ''): raise ValueError('Команда open принимает только прямые ссылки HH')
                if not webbrowser.open(row['url']): raise ValueError('Браузер не открылся; перейдите по ссылке: '+row['url'])
                print('Откройте вакансию и отправьте отклик вручную. Статус не изменён.')
            else:
                if row['status'] not in ('new','review','draft') or row['track']=='unknown' or row['title'].startswith('HH #'):
                    raise ValueError('Нужна уточнённая вакансия без ранее отправленного отклика')
                if db.execute('SELECT 1 FROM email_outbox WHERE job_id=?',(a.id,)).fetchone():
                    raise ValueError('Попытка отправки уже зарегистрирована. Проверьте Gmail и outbox; повтор заблокирован.')
                if enabled(cfg):
                    raise ValueError('В режиме Fullstack AI используйте проверенный локальный пакет через вкладку Рассылка')
                user,password=credentials()
                msg=build_message(user,a.to,'Отклик: '+row['title'],Path(a.letter_file).read_text(),a.resume)
                print(f'От: {user}\nКому: {a.to}\nТема: {msg["Subject"]}\nРезюме: {Path(a.resume).resolve()}\n\n{msg.get_body().get_content()}')
                if input('Подтвердите, что адрес опубликован для откликов и письмо верно. Введите SEND: ')!='SEND':
                    print('Отменено; письмо не отправлено'); return 0
                db.execute('INSERT INTO email_outbox(job_id,recipient,message_id,state) VALUES (?,?,?,?)',(a.id,a.to,str(msg['Message-ID']),'pending')); db.commit()
                try:
                    deliver(msg,password)
                except Exception as exc:
                    db.execute("UPDATE email_outbox SET state='uncertain' WHERE job_id=?",(a.id,)); db.commit()
                    print(f'Отправка не подтверждена ({type(exc).__name__}). Проверьте Gmail; повтор заблокирован.',file=sys.stderr); return 1
                db.execute("UPDATE email_outbox SET state='accepted' WHERE job_id=?",(a.id,))
                db.execute("UPDATE jobs SET status='applied' WHERE id=?",(a.id,))
                db.execute("INSERT INTO history(job_id,status,note) VALUES (?,'applied',?)",(a.id,'SMTP принял письмо: '+str(msg['Message-ID'])))
                db.commit(); print('SMTP принял письмо. Доставка/прочтение не подтверждены.')
        elif a.cmd=='queue':
            for track in cfg['tracks']:
                print(f'\n=== {track} ===')
                for r in db.execute("SELECT * FROM jobs WHERE track=? AND score>=? AND status IN ('new','review','draft') AND NOT EXISTS (SELECT 1 FROM email_outbox o WHERE o.job_id=jobs.id) ORDER BY score DESC,id LIMIT ?",(track,a.min_score,a.per_track)):
                    print(f"{r['id']} | {r['score']}/100 | {r['title']} — {r['company']}\n  {r['url']}")
        elif a.cmd=='outbox':
            for r in db.execute('SELECT * FROM email_outbox ORDER BY created_at DESC'):
                print(' | '.join(str(r[k]) for k in ('job_id','recipient','state','message_id','created_at')))
        elif a.cmd in ('search','import'):
            if a.cmd=='search': jobs=hh_search(cfg,a.pages)
            else: jobs=json.loads(Path(a.file).read_text())
            count=0
            for job in jobs:
                store(db,job,cfg); db.commit(); count+=1
            print(f'Обработано: {count}. Уникальных в базе: {db.execute("SELECT count(*) FROM jobs").fetchone()[0]}')
        elif a.cmd=='list':
            sql='SELECT * FROM jobs WHERE 1=1'; params=[]
            for key in ('track','status'):
                if getattr(a,key): sql+=f' AND {key}=?'; params.append(getattr(a,key))
            for row in db.execute(sql+' ORDER BY score DESC, id LIMIT ?',params+[a.limit]):
                print(f"{row['id']} | {row['score']}/100 | {row['track']} | {row['status']} | {row['title']} — {row['company']}\n  {row['url']} | {row['matches']}")
        elif a.cmd in ('draft','status'):
            row=db.execute('SELECT * FROM jobs WHERE id=?',(a.id,)).fetchone()
            if not row: raise ValueError('Вакансия не найдена')
            if a.cmd=='draft':
                if row['track'] not in cfg['tracks'] or row['title'].startswith('HH #'): raise ValueError('Уточните название и описание вакансии через add-hh')
                letter=draft_letter(row,cfg); db.execute('UPDATE jobs SET letter=? WHERE id=?',(letter,a.id)); print(letter)
                if row['status'] in ('new','review','draft'):
                    db.execute("UPDATE jobs SET status='draft' WHERE id=?",(a.id,)); db.execute("INSERT INTO history(job_id,status,note) VALUES (?,'draft','Локальный черновик')",(a.id,))
            else:
                if a.status in ('applied','rejected','interview','offer') and (not a.confirmed or not a.note.strip()): raise ValueError('Для подтверждённого статуса нужны --confirmed и --note с источником')
                db.execute('UPDATE jobs SET status=? WHERE id=?',(a.status,a.id)); db.execute('INSERT INTO history(job_id,status,note) VALUES (?,?,?)',(a.id,a.status,a.note)); print('Статус сохранён локально')
            db.commit()
        elif a.cmd=='export':
            with open(a.file,'w',encoding='utf-8-sig',newline='') as f:
                w=csv.writer(f); w.writerow(FIELDS)
                for r in db.execute('SELECT * FROM jobs ORDER BY score DESC'): w.writerow([r[k] for k in FIELDS])
            print('CSV сохранён')
        elif a.cmd=='stats':
            for row in db.execute('SELECT track,status,count(*) AS n FROM jobs GROUP BY track,status ORDER BY track,status'): print(f"{row['track']} | {row['status']} | {row['n']}")
    except (ValueError,KeyError,HTTPError,URLError,OSError,imaplib.IMAP4.error,smtplib.SMTPException,sqlite3.Error,EOFError) as exc:
        print(f'Ошибка: {exc}. Проверьте outbox при ошибке отправки.',file=sys.stderr); return 1
    finally: db.close()
    return 0

if __name__=='__main__': sys.exit(main())
