"use client";

import { useEffect, useState, type FormEvent } from "react";
import { JobActions, MailImport, SourceSync } from "./job-actions";
import SchedulerPanel from "./scheduler";
import TrackerPanel from "./tracker";
import OutgoingPanel from "./outgoing";
import ApplicationPack from "./application-pack";
import ResumeInventory from "./resume-inventory";
import SourceQuality from "./source-quality";
import LeadInbox from "./lead-inbox";

type Job = { id: string; title: string; company: string | null; url: string | null; description: string | null; track: string; status: string; score: number; salary_from: number | null; salary_to: number | null; currency: string | null; gross: number | null; letter: string | null };
type Stats = { total: number; groups: {track: string; status: string; count: number}[] };
type Health = {status: string; model: string; profile_configured: boolean};
type Candidate = {id: string; title: string; url: string; track: string; score: number; matches: string[]; gaps: string[]; unknowns: string[]; letter: string; letter_source: string};
type Lead = {id:string;title:string;url:string;track:string;algorithm_score:number;description:string;salary_from:number|null;salary_to:number|null;currency:string|null};
type NearMatch = {id:string;title:string;url:string|null;company:string|null;track:string;score:number;matches:string[];gaps:string[];unknowns:string[]};
type Report = {near_matches?:NearMatch[];new_attempts?:number;refresh_pending?:number;needs_details?: Lead[]; queue: Candidate[]; errors: {id: string; stage: string; error: string}[]; assessed: number; cache_hits: number; prefiltered?: Record<string,number>; remaining?: number; metadata_repaired?: number; assessments?: {id:string;title:string;track:string;score:number;algorithm_score:number;description_length:number;matches:string[];gaps:string[];unknowns:string[];cache_hit:boolean}[]};
type AITask = {id:string|null;state:"idle"|"running"|"success"|"error"|"stopped";busy:boolean;stopping?:boolean;error:string|null;progress:{stage:string;title:string|null;assessed:number;queued:number;errors:number;needs_details:number}|null};
const stageNames: Record<string,string> = {starting:"Запуск",selecting:"Отбор вакансий",analysis:"Оценка вакансии",ranking:"Ранжирование",letter:"Подготовка письма",saving:"Сохранение"};
type List = {items: Job[]; total: number};
const tracks: Record<string,string> = {frontend:"Frontend (история)", ai:"Fullstack AI Developer / AI Engineer", unknown:"Не определено"};
const statuses: Record<string,string> = {new:"Новая",review:"На проверке",draft:"Черновик",applied:"Отклик",rejected:"Отказ",interview:"Собеседование",offer:"Оффер",skipped:"Пропущена"};
const pageSize = 20;
const number = new Intl.NumberFormat("ru-RU");
const errorText = (e: unknown) => e instanceof Error ? e.message : "Неизвестная ошибка";

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch("/api/agent/" + path, {...init, cache:"no-store"});
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail ?? data));
  return data as T;
}
const post = (body: object): RequestInit => ({method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)});
function safeUrl(raw: string | null) {
  try {
    const url = new URL(raw ?? "");
    return url.protocol === "https:" && !url.username && !url.password && (((url.hostname === "hh.ru" || url.hostname.endsWith(".hh.ru")) && /^\/vacancy\/\d+\/?$/.test(url.pathname)) || (url.hostname === "getmatch.ru" && /^\/vacancies\/\d+(?:-[a-zA-Z0-9-]+)?\/?$/.test(url.pathname)) || (url.hostname === "jobicy.com" && url.pathname.startsWith("/jobs/")) || (url.hostname === "weworkremotely.com" && /^\/remote-jobs\/[a-zA-Z0-9-]+\/?$/.test(url.pathname)) || (url.hostname === "career.habr.com" && /^\/vacancies\/\d+\/?$/.test(url.pathname)) || (["trudvsem.ru","www.trudvsem.ru"].includes(url.hostname) && url.pathname.startsWith("/vacancy/card/"))) ? url.href : null;
  } catch { return null; }
}
function salary(job: Job) {
  const parts = [job.salary_from, job.salary_to];
  if (parts.every(v => v == null)) return "Не указана";
  const value = parts[0] != null && parts[1] != null ? parts.map(v => number.format(v!)).join("–") : parts[0] != null ? "от " + number.format(parts[0]) : "до " + number.format(parts[1]!);
  return value + " " + (job.currency === "RUR" ? "₽" : job.currency ?? "") + (job.gross === 1 ? " до налога" : job.gross === 0 ? " на руки" : "");
}

function DescriptionEditor({id,onSaved,title}:{id:string;onSaved:()=>void;title?:string}) {
  const needsTitle = /^(HH|getmatch) #/.test(title??"");
  const [newTitle,setNewTitle] = useState("");
  const [value,setValue]=useState("");
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState("");
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if(busy||value.trim().length<30||(needsTitle&&!newTitle.trim()))return;
    setBusy(true);setNotice("");
    try {
      await api<Job>("jobs/"+encodeURIComponent(id)+"/description",post({description:value.trim(),...(needsTitle?{title:newTitle.trim()}: {})}));
      setValue("");setNotice("Описание сохранено. Повторите AI-анализ.");onSaved();
    } catch(e) {setNotice(errorText(e));}
    finally {setBusy(false);}
  }
  return <form className="stack" onSubmit={submit}>
    {needsTitle&&<label>Название вакансии<input required maxLength={300} value={newTitle} onChange={e=>setNewTitle(e.target.value)}/></label>}
    <label>Полное описание с сайта<textarea rows={8} required minLength={30} maxLength={28000} value={value} onChange={e=>setValue(e.target.value)} placeholder="Вставьте обязанности, требования, условия и формат работы"/></label>
    <button className="secondary" disabled={busy||value.trim().length<30||(needsTitle&&!newTitle.trim())}>{busy?"Сохранение…":"Сохранить полное описание"}</button>
    {notice&&<p role="status">{notice}</p>}
  </form>;
}

export default function Home() {
  const [tab,setTab] = useState<"jobs"|"queue"|"add"|"import"|"scheduler"|"tracker"|"outgoing"|"leads">("jobs");
  const [health,setHealth] = useState<Health|null>(null);
  const [stats,setStats] = useState<Stats|null>(null);
  const [list,setList] = useState<List|null>(null);
  const [track,setTrack] = useState("");
  const [status,setStatus] = useState("");
  const [page,setPage] = useState(0);
  const [reload,setReload] = useState(0);
  const [loading,setLoading] = useState(true);
  const [error,setError] = useState("");
  const [detail,setDetail] = useState<Job|null>(null);
  const [form,setForm] = useState({url:"",title:"",company:"",description:""});
  const [saving,setSaving] = useState(false);
  const [formError,setFormError] = useState("");
  const [batch,setBatch] = useState({limit:"5",min_score:"70",per_track:"3",refresh:false,all:true});
  const [report,setReport] = useState<Report|null>(null);
  const [task,setTask] = useState<AITask|null>(null);
  const [starting,setStarting] = useState(false);
  const [pollError,setPollError] = useState("");
  const running = starting || task?.state === "running" || !!task?.busy;
  const [batchError,setBatchError] = useState("");
  const [letters,setLetters] = useState<Record<string,string>>({});
  const [copyStatus,setCopyStatus] = useState("");
  const [letterBusy,setLetterBusy] = useState<string|null>(null);
  const [letterNotice,setLetterNotice] = useState<Record<string,string>>({});

  useEffect(() => {
    const controller = new AbortController();
    const init = {signal:controller.signal};
    Promise.all([api<Health>("health",init),api<Stats>("stats",init)])
      .then(([h,s]) => {setHealth(h);setStats(s);})
      .catch(() => {if (!controller.signal.aborted) {setHealth(null);setStats(null);}});
    return () => controller.abort();
  },[reload]);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);setError("");setList(null);
    const query = new URLSearchParams({limit:String(pageSize),offset:String(page*pageSize)});
    if (track) query.set("track",track);
    if (status) query.set("status",status);
    api<List>("jobs?"+query,{signal:controller.signal})
      .then(setList)
      .catch(e => {if (!controller.signal.aborted) setError(errorText(e));})
      .finally(() => {if (!controller.signal.aborted) setLoading(false);});
    return () => controller.abort();
  },[track,status,page,reload]);

  useEffect(()=>{
    if(tab!=="queue"||starting)return;
    const controller=new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll(){
      try {
        const s=await api<AITask>("ai/task",{signal:controller.signal});
        if(!controller.signal.aborted){setTask(s);setPollError("");}
      } catch(e) {if(!controller.signal.aborted)setPollError(errorText(e));}
      finally {if(!controller.signal.aborted)timer=setTimeout(poll,2000);}
    }
    void poll();
    return ()=>{controller.abort();clearTimeout(timer);};
  },[tab,starting]);

  useEffect(()=>{
    if(tab!=="queue"||running||!task)return;
    const controller=new AbortController();
    api<Report>("ai/queue",{signal:controller.signal}).then(r=>{if(!controller.signal.aborted)setReport(r);}).catch(e=>{if(!controller.signal.aborted)setBatchError(errorText(e));});
    return ()=>controller.abort();
  },[tab,reload,running,task?.id,task?.state]);

  async function addJob(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();setSaving(true);setFormError("");
    try {
      await api<Job>("jobs",post({url:form.url.trim(),title:form.title.trim(),...(form.company.trim()?{company:form.company.trim()}:{}),...(form.description.trim()?{description:form.description.trim()}: {})}));
      setForm({url:"",title:"",company:"",description:""});setTrack("");setStatus("");setPage(0);setReload(n=>n+1);setTab("jobs");
    } catch (e) {setFormError(errorText(e));} finally {setSaving(false);}
  }
  const validInteger = (value: string, min: number, max: number) => value.trim() !== "" && Number.isInteger(Number(value)) && Number(value) >= min && Number(value) <= max;
  const batchValid = (batch.all || validInteger(batch.limit,1,200)) && validInteger(batch.min_score,0,100) && validInteger(batch.per_track,1,50);
  async function runBatch(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (running) return;
    if (!batchValid) {setBatchError("Введите целые числа в допустимых диапазонах.");return;}
    setStarting(true);setBatchError("");setLetters({});setCopyStatus("");setLetterNotice({});
    try {setTask(await api<AITask>("ai/task",post({limit:batch.all?0:Number(batch.limit),min_score:Number(batch.min_score),per_track:Number(batch.per_track),refresh:batch.refresh})));}
    catch(e) {setBatchError(errorText(e));}
    finally {setStarting(false);}
  }
  async function stopAI() {
    try {setTask(await api<AITask>("ai/task/stop",post({})));}
    catch(e){setBatchError(errorText(e));}
  }
  async function saveQueueLetter(c: Candidate) {
    setLetterBusy(c.id);
    try {
      const job = await api<Job>("jobs/"+encodeURIComponent(c.id)+"/letter",post({letter:letters[c.id]??c.letter}));
      setLetterNotice(n=>({...n,[c.id]:"Черновик сохранён в базе"}));
      setLetters(l=>({...l,[c.id]:job.letter??""}));
      setReload(n=>n+1);
      setDetail(d=>d?.id===job.id?job:d);
    } catch(e) {setLetterNotice(n=>({...n,[c.id]:errorText(e)}));}
    finally {setLetterBusy(null);}
  }
  const count = (values: string[]) => stats?.groups.filter(g=>values.includes(g.status)).reduce((sum,g)=>sum+g.count,0);
  const total = list?.total ?? 0;
  return <div className="shell">
    <aside className="sidebar">
      <div className="brand"><span className="logo">JA</span><div>Job Search<small>Локальный агент</small></div></div>
      <nav aria-label="Разделы">
        <button className={tab==="jobs"?"active":""} onClick={()=>setTab("jobs")}>01　Вакансии</button>
        <button className={tab==="queue"?"active":""} onClick={()=>setTab("queue")}>02　AI-очередь</button>
        <button className={tab==="add"?"active":""} onClick={()=>setTab("add")}>03　Добавить</button>
        <button className={tab==="import"?"active":""} onClick={()=>setTab("import")}>04　Источники</button>
        <button className={tab==="scheduler"?"active":""} onClick={()=>setTab("scheduler")}>05　Планировщик</button>
        <button className={tab==="tracker"?"active":""} onClick={()=>setTab("tracker")}>06　Отклики</button>
        <button className={tab==="outgoing"?"active":""} onClick={()=>setTab("outgoing")}>07　Рассылка</button>
        <button className={tab==="leads"?"active":""} onClick={()=>setTab("leads")}>08　Уточнение</button>
      </nav>
      <div className="local"><span className={health?"dot good":"dot"}/>{health?"Backend подключён":"Нет связи с backend"}<small>{health?.model ?? "127.0.0.1:8010"}</small></div>
    </aside>
    <main>
      <header><div><div className="eyebrow">Рабочее пространство / Поиск работы</div><h1>{tab==="jobs"?"Вакансии":tab==="queue"?"AI-очередь":tab==="import"?"Импорт вакансий":tab==="scheduler"?"Планировщик":tab==="tracker"?"Отклики и ответы":tab==="outgoing"?"Рассылка резюме":tab==="leads"?"Уточнение вакансий":"Новая вакансия"}</h1><p>Оценивайте предложения и готовьте отклики локально.</p></div><button className="secondary" onClick={()=>setReload(n=>n+1)}>Обновить</button></header>
      {health && !health.profile_configured && <div role="alert" className="notice">Не найден config.local.json. Настройте профиль перед AI-анализом.</div>}
      <section className="metrics" aria-label="Статистика">
        {[["Всего",stats?.total],["В работе",count(["new","review","draft"])],["Отклик / далее",count(["applied","rejected","interview","offer"])],["Собеседования",count(["interview"])]].map(([label,value])=><div className="metric" key={label}><span>{label}</span><strong>{value ?? "—"}</strong></div>)}
      </section>
      {tab==="import" && <SourceQuality revision={reload}/>}
      {tab==="import" && <ResumeInventory revision={reload}/>}
      {tab==="tracker" && <TrackerPanel revision={reload} onChange={()=>setReload(n=>n+1)}/>}
      {tab==="outgoing" && <OutgoingPanel revision={reload} onChange={()=>setReload(n=>n+1)}/>}
      {tab==="leads" && <LeadInbox revision={reload} onChange={()=>setReload(n=>n+1)} onQueue={()=>setTab("queue")}/>}
      {tab==="jobs" && <section className="panel">
        <div className="panelHead"><div><h2>База вакансий</h2><p>Исходный алгоритмический балл, не оценка AI.</p></div><button className="primary" onClick={()=>setTab("add")}>+ Добавить вакансию</button></div>
        <div className="filters"><label>Направление<select value={track} onChange={e=>{setTrack(e.target.value);setPage(0);}}><option value="">Все</option>{Object.entries(tracks).map(([v,l])=><option key={v} value={v}>{l}</option>)}</select></label><label>Статус<select value={status} onChange={e=>{setStatus(e.target.value);setPage(0);}}><option value="">Все</option>{Object.entries(statuses).map(([v,l])=><option key={v} value={v}>{l}</option>)}</select></label></div>
        {error && <div role="alert" className="notice">{error}</div>}
        {loading ? <p className="empty">Загрузка…</p> : list && list.items.length===0 ? <p className="empty">Вакансий не найдено. Добавьте новую или измените фильтры.</p> : list && <>
          <div className="tableWrap"><table><thead><tr><th>Вакансия / компания</th><th>Направление</th><th>Зарплата</th><th>Балл</th><th>Статус</th></tr></thead><tbody>{list.items.map(j=><tr key={j.id}><td><button className="link" onClick={()=>setDetail(j)}>{j.title}</button><small>{j.company || "Компания не указана"} · {j.id}</small></td><td>{tracks[j.track]??j.track}</td><td>{salary(j)}</td><td><span className="score">{j.score}/100</span></td><td><span className="pill">{statuses[j.status]??j.status}</span></td></tr>)}</tbody></table></div>
          <div className="pagination"><span>{page*pageSize+1}–{Math.min((page+1)*pageSize,total)} из {total}</span><div><button className="secondary" disabled={!page} onClick={()=>setPage(p=>p-1)}>Назад</button> <button className="secondary" disabled={(page+1)*pageSize>=total} onClick={()=>setPage(p=>p+1)}>Далее</button></div></div>
        </>}
        {detail && <article className="detail"><div className="panelHead"><h2>{detail.title}</h2><button className="secondary" onClick={()=>setDetail(null)}>Закрыть</button></div><p>{detail.company || "Компания не указана"}</p><p className="preserve">{detail.description || "Описание отсутствует"}</p>{safeUrl(detail.url)&&<a href={safeUrl(detail.url)!} target="_blank" rel="noreferrer">Открыть источник ↗</a>}{["new","review","draft"].includes(detail.status)&&<details><summary>Уточнить описание вакансии</summary><DescriptionEditor key={detail.id} id={detail.id} title={detail.title} onSaved={()=>{void api<Job>("jobs/"+encodeURIComponent(detail.id)).then(j=>{setDetail(d=>d?.id===j.id?j:d);setReload(n=>n+1);}).catch(e=>setError(errorText(e)));}}/></details>}<JobActions key={detail.id} job={detail} onChange={j=>{setDetail(d=>d?{...d,...j}:d);setReload(n=>n+1);}}/>{["new","review","draft"].includes(detail.status)&&<ApplicationPack key={'pack:'+detail.id} id={detail.id} revision={reload} onChange={()=>{setReload(n=>n+1);void api<Job>("jobs/"+encodeURIComponent(detail.id)).then(j=>setDetail(d=>d?.id===j.id?j:d)).catch(e=>setError(errorText(e)));}}/>}</article>}
      </section>}
      {tab==="add" && <section className="panel"><h2>Добавить или уточнить вакансию HH / getmatch</h2><p>Вставьте прямую ссылку, название и описание. Статус существующей вакансии сохраняется.</p><form className="stack" onSubmit={addJob}>
        <label>Ссылка HH / getmatch<input type="url" required maxLength={2048} value={form.url} onChange={e=>setForm(f=>({...f,url:e.target.value}))} placeholder="https://hh.ru/vacancy/123"/></label>
        <label>Название<input required maxLength={300} value={form.title} onChange={e=>setForm(f=>({...f,title:e.target.value}))}/></label>
        <label>Компания<input maxLength={300} value={form.company} onChange={e=>setForm(f=>({...f,company:e.target.value}))}/></label>
        <label>Описание и требования<textarea rows={10} maxLength={30000} value={form.description} onChange={e=>setForm(f=>({...f,description:e.target.value}))}/></label>
        {formError&&<div role="alert" className="notice">{formError}</div>}<button className="primary" disabled={saving}>{saving?"Сохранение…":"Сохранить вакансию"}</button></form></section>}
      {tab==="import" && (
        <>
          <SourceSync onImported={()=>{setReload(n=>n+1);setPage(0);}}/>
          <MailImport onImported={()=>{setReload(n=>n+1);setPage(0);}}/>
        </>
      )}
      {tab==="scheduler" && <SchedulerPanel/>}
      {tab==="queue" && <section className="panel"><h2>Подготовить AI-очередь</h2><p>Оценка и письмо формируются локальной моделью. Отклики не отправляются.</p><form onSubmit={runBatch} className="filters batch">
        <label className="check"><input type="checkbox" checked={batch.all} disabled={running} onChange={e=>setBatch(b=>({...b,all:e.target.checked}))}/> Оценить все доступные вакансии</label>
        {!batch.all&&<label>Новых AI-оценок<input type="number" min={1} max={200} required disabled={running} value={batch.limit} onChange={e=>setBatch(b=>({...b,limit:e.target.value}))}/></label>}
        <label>Минимальный AI-балл<input type="number" min={0} max={100} required value={batch.min_score} onChange={e=>setBatch(b=>({...b,min_score:e.target.value}))}/></label>
        <label>Максимум писем<input type="number" min={1} max={50} required value={batch.per_track} onChange={e=>setBatch(b=>({...b,per_track:e.target.value}))}/></label>
        <label className="check"><input type="checkbox" checked={batch.refresh} onChange={e=>setBatch(b=>({...b,refresh:e.target.checked}))}/> Обновить кеш</label><button className="primary" disabled={!task||!!pollError||running||!batchValid}>{running?"AI обрабатывает…":"Запустить AI"}</button>
      </form>{task?.state==="running"&&<button className="secondary" disabled={task.stopping} onClick={()=>void stopAI()}>{task.stopping?"Остановка…":"Остановить AI"}</button>}{!running&&task?.state==="stopped"&&<p role="status">Анализ остановлен. Новые оценки сохранены в кеше, последняя завершённая очередь не изменена.</p>}{running&&<p role="status" className="notice">{task?.state==="running" ? "AI: "+(stageNames[task.progress?.stage??""]??"Обработка") : starting?"Запуск задачи…":"Другая операция выполняется на backend."} {task?.state==="running"&&task.progress&&<> · Оценено: {task.progress.assessed} · Писем: {task.progress.queued} · Ошибок: {task.progress.errors} · Требуется описание: {task.progress.needs_details}{task.progress.title&&<> · {task.progress.title}</>}</>} Можно закрыть или обновить страницу.</p>}{pollError&&<p role="alert" className="notice">Не удалось проверить статус: {pollError}. Проверка повторится автоматически.</p>}{task?.state==="error"&&<p role="alert" className="notice">AI-задача завершилась ошибкой: {task.error}. Проверьте терминал backend.</p>}{!running&&task?.state==="success"&&<p role="status">Последняя AI-задача завершена. Результат сохранён.</p>}{batchError&&<div role="alert" className="notice">{batchError}</div>}
      {!running&&report&&<><div className="summary">Оценено: {report.assessed} · Новых запросов анализа: {report.new_attempts??"—"} · Кеш: {report.cache_hits} · В очереди: {report.queue.length} · Ошибок: {report.errors.length} · Исключено до AI: {Object.values(report.prefiltered??{}).reduce((a,b)=>a+b,0)}</div>{report.errors.length>0&&<div className="notice">{report.errors.map((e,i)=><div key={i}>{e.id}: {e.stage} — {e.error}</div>)}</div>}{report.assessments&&<details className="detail"><summary>Все AI-оценки ({report.assessments.length}) · ожидают оценки: {report.remaining??0} · ждут обновления кеша: {report.refresh_pending??0}</summary>{report.assessments.map(a=><div key={a.id}><p><strong>{a.title}</strong> · {tracks[a.track]??a.track} · {a.score}/100 AI</p><small>Алгоритм: {a.algorithm_score} · описание: {a.description_length} символов{a.cache_hit?" · кеш":""}</small><p>Пробелы: {a.gaps.join(", ")||"—"}</p><p>Неизвестно: {a.unknowns.join(", ")||"—"}</p></div>)}</details>}{!!report.near_matches?.length&&<section className="detail"><h3>На ручную проверку ({report.near_matches.length})</h3><p>Близкие к порогу вакансии (от 60 баллов), без автоматического создания письма. Проверьте обязательные требования в оригинале.</p>{report.near_matches.map(a=><details key={a.id} className="detail"><summary>{a.title} · {tracks[a.track]??a.track} · {a.score}/100</summary><p>{a.company||"Компания не указана"}</p><p>Совпадения: {a.matches.join(", ")||"—"}</p><p>Пробелы: {a.gaps.join("; ")||"—"}</p><p>Неизвестно: {a.unknowns.join("; ")||"—"}</p>{safeUrl(a.url)&&<a href={safeUrl(a.url)!} target="_blank" rel="noreferrer">Открыть источник ↗</a>} <button className="secondary" onClick={()=>void api<Job>("jobs/"+encodeURIComponent(a.id)).then(j=>{setDetail(j);setTab("jobs");}).catch(e=>setBatchError(errorText(e)))}>Открыть карточку</button></details>)}</section>}{!!report.needs_details?.length&&<section className="detail"><h3>Требуется полное описание ({report.needs_details.length})</h3><p>RSS и уведомления могут содержать только ссылки или краткие анонсы. Эти вакансии не отклонены и пока не оценены моделью.</p>{report.needs_details.map(lead=><details key={lead.id} className="detail"><summary>{lead.title} · {tracks[lead.track]??lead.track} · {lead.algorithm_score}/100 предварительно</summary>{safeUrl(lead.url)&&<a href={safeUrl(lead.url)!} target="_blank" rel="noreferrer">Открыть вакансию ↗</a>}<p className="preserve">{lead.description}</p><DescriptionEditor id={lead.id} title={lead.title} onSaved={()=>setReload(n=>n+1)}/></details>)}</section>}{report.queue.length===0&&<p className="empty">Нет вакансий выше заданного порога. Проверьте близкие к порогу варианты и полный список оценок.</p>}{report.queue.map(c=><article className="candidate" key={c.id}><div className="panelHead"><div><small>{tracks[c.track]??c.track}</small><h3>{c.title}</h3></div><span className="score ai">{c.score}/100 AI</span></div><div className="findings">{[["Совпадения",c.matches],["Пробелы",c.gaps],["Неизвестно",c.unknowns]].map(([label,items])=><div key={label as string}><strong>{label as string}</strong><p>{(items as string[]).join(", ")||"—"}</p></div>)}</div><label>Письмо ({c.letter_source==="existing"?"существующий черновик":c.letter_source==="template"?"проверочный шаблон":"AI-черновик"})<textarea rows={7} value={letters[c.id]??c.letter} onChange={e=>setLetters(l=>({...l,[c.id]:e.target.value}))}/></label><p className="muted">Проверьте факты и нажмите «Сохранить черновик», чтобы записать письмо в базу.</p><div className="actions"><button className="primary" disabled={letterBusy!==null} onClick={()=>saveQueueLetter(c)}>{letterBusy===c.id?"Сохранение…":"Сохранить черновик"}</button><button className="secondary" onClick={async()=>{try{await navigator.clipboard.writeText(letters[c.id]??c.letter);setCopyStatus(c.id+": скопировано");}catch{setCopyStatus("Не удалось скопировать. Выделите текст вручную.");}}}>Копировать письмо</button>{safeUrl(c.url)&&<a href={safeUrl(c.url)!} target="_blank" rel="noreferrer">Открыть источник ↗</a>}</div>{letterNotice[c.id]&&<p role="status">{letterNotice[c.id]}</p>}</article>)}<p role="status">{copyStatus}</p></>}
      </section>}
      <footer>Job Search Agent · Локальный MVP · Отправка откликов только вручную</footer>
    </main>
  </div>;
}
