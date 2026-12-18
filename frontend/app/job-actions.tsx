"use client";
import { useEffect, useState, type FormEvent } from "react";

type Job = {id:string;status:string;letter:string|null};
type History = {status:string;note:string;created_at:string};
const labels: Record<string,string> = {new:"Новая",review:"На проверке",draft:"Черновик",applied:"Отклик отправлен",rejected:"Отказ",interview:"Собеседование",offer:"Оффер",skipped:"Пропущена"};
const confirmedStatuses = ["applied","rejected","interview","offer"];
async function call<T>(path:string, body?:object, signal?:AbortSignal):Promise<T> {
  const response = await fetch("/api/agent/"+path,{cache:"no-store",signal,...(body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})});
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail==="string"?data.detail:JSON.stringify(data.detail));
  return data;
}
const errorText=(e:unknown)=>e instanceof Error?e.message:"Неизвестная ошибка";

export function JobActions({job,onChange}:{job:Job;onChange:(job:Job)=>void}) {
  const [status,setStatus]=useState(job.status);
  const [note,setNote]=useState("");
  const [confirmed,setConfirmed]=useState(false);
  const [letter,setLetter]=useState(job.letter??"");
  const [history,setHistory]=useState<History[]>([]);
  const [historyError,setHistoryError]=useState("");
  const [revision,setRevision]=useState(0);
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState("");
  const path="jobs/"+encodeURIComponent(job.id);
  const requiresConfirmation=confirmedStatuses.includes(status);
  useEffect(()=>{
    const controller=new AbortController();
    setHistoryError("");
    call<History[]>(path+"/history",undefined,controller.signal).then(setHistory).catch(e=>{if(!controller.signal.aborted)setHistoryError(errorText(e));});
    return ()=>controller.abort();
  },[path,revision]);
  useEffect(()=>{setLetter(job.letter??"");setStatus(job.status);},[job.letter,job.status]);
  async function save(kind:"letter"|"status",body:object) {
    setBusy(true);setNotice("");
    try {
      const updated=await call<Job>(path+"/"+kind,body);
      onChange(updated);setRevision(r=>r+1);
      if(kind==="status"){setNote("");setConfirmed(false);}
      setNotice(kind==="letter"?"Черновик сохранён":"Статус сохранён");
    } catch(e){setNotice(errorText(e));}
    finally{setBusy(false);}
  }
  return <div className="stack">
    <h3>Сопроводительное письмо</h3>
    <textarea aria-label="Сопроводительное письмо" rows={6} maxLength={20000} value={letter} onChange={e=>setLetter(e.target.value)} readOnly={!["new","review","draft"].includes(job.status)}/>
    <button className="secondary" disabled={busy||!letter.trim()||!["new","review","draft"].includes(job.status)} onClick={()=>save("letter",{letter})}>Сохранить черновик</button>
    <h3>Статус и история</h3>
    <form className="stack" onSubmit={(e:FormEvent<HTMLFormElement>)=>{e.preventDefault();void save("status",{status,note,confirmed});}}>
      <label>Статус<select value={status} onChange={e=>{setStatus(e.target.value);setConfirmed(false);}}>{Object.entries(labels).filter(([v])=>!confirmedStatuses.includes(job.status)||confirmedStatuses.includes(v)).map(([v,l])=><option key={v} value={v}>{l}</option>)}</select></label>
      <label>Источник / примечание<textarea rows={2} required={requiresConfirmation} maxLength={2000} value={note} onChange={e=>setNote(e.target.value)} placeholder="Например: отклик подтверждён в личном кабинете HH"/></label>
      {requiresConfirmation&&<label className="check"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/> Событие действительно произошло, я проверил источник</label>}
      <button className="primary" disabled={busy||(requiresConfirmation&&(!confirmed||!note.trim()))}>Сохранить статус</button>
    </form>
    {notice&&<p role="status">{notice}</p>}
    {historyError&&<p role="alert">{historyError}</p>}
    {history.length>0&&<div>{history.map((h,i)=><div className="detail" key={i}><strong>{labels[h.status]??h.status}</strong><small>{h.created_at} UTC</small><p className="preserve">{h.note}</p></div>)}</div>}
  </div>;
}

export function MailImport({onImported}:{onImported:()=>void}) {
  const [file,setFile]=useState<File|null>(null);
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");
  async function submit(e:FormEvent<HTMLFormElement>) {
    e.preventDefault();if(!file)return;setBusy(true);setMessage("");
    try {
      if(file.size>2000000)throw new Error("Максимальный размер файла — 2 МБ");
      const bytes=new Uint8Array(await file.arrayBuffer());
      let raw="";
      for(let i=0;i<bytes.length;i+=8192)raw+=String.fromCharCode(...bytes.subarray(i,i+8192));
      const result=await call<{found:number;added:number;duplicates:number}>("import/mail",{eml_base64:btoa(raw)});
      setMessage("Найдено: "+result.found+" · Добавлено: "+result.added+" · Дубли: "+result.duplicates);
      onImported();
    }catch(e){setMessage(errorText(e));}finally{setBusy(false);}
  }
  return <section className="panel"><h2>Импорт уведомления HH / getmatch</h2><p>Загрузите скачанное из почты письмо .eml. Извлекаются только прямые ссылки на вакансии HH и getmatch; описания, зарплаты и актуальность нужно проверить отдельно. Письмо не сохраняется в базе целиком.</p>
    <form className="stack" onSubmit={submit}><label>Файл EML<input type="file" accept=".eml,message/rfc822" required onChange={e=>setFile(e.target.files?.[0]??null)}/></label>
    <button className="primary" disabled={busy||!file}>{busy?"Импорт…":"Импортировать вакансии"}</button></form>{message&&<div className="notice" role="status">{message}</div>}
  </section>;
}

type SyncResult = {source:string;cooldown:boolean;received?:number;matched:number;added:number;duplicates:number;has_more?:boolean};

type SourceStatus = {state:string;attempted_at:string|null;finished_at?:string|null;next_at:string|null;cooldown:boolean;last_result:null|{received:number|null;matched:number;added:number;duplicates:number;excluded?:Record<string,number>;error?:string;http_status?:number;network_error?:string}};
const excludedLabels:Record<string,string> = {invalid_item:"Неверная запись",title_or_id:"Неподходящая должность или ID",invalid_url:"Неверная ссылка",publication_date:"Дата публикации",expired:"Истёк срок",level:"Уровень",geography:"Регион"};
const dateLabel=(date:string|null|undefined)=>date?new Date(date).toLocaleString("ru-RU"):"—";

export function SourceSync({onImported}:{onImported:()=>void}) {
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");
  const [info,setInfo]=useState<SourceStatus|null>(null);
  const [statusError,setStatusError]=useState("");
  async function loadStatus(){
    try{setInfo(await call<SourceStatus>("sources/jobicy"));setStatusError("");}
    catch(e){setStatusError(errorText(e));}
  }
  useEffect(()=>{void loadStatus();const timer=setInterval(()=>void loadStatus(),30000);return ()=>clearInterval(timer);},[]);
  async function sync() {
    setBusy(true);setMessage("");
    try {
      const result=await call<SyncResult>("sources/jobicy",{});
      setMessage(result.cooldown?"Синхронизация уже запускалась в течение часа.":"Получено: "+result.received+" · Подходят по фильтрам: "+result.matched+" · Добавлено: "+result.added+" · Дубли: "+result.duplicates+(result.has_more?" · Есть дополнительные страницы, пока не загружены":""));
      onImported();
    }catch(e){setMessage(errorText(e));}finally{setBusy(false);void loadStatus();}
  }
  return <section className="panel" style={{marginBottom:16}}>
    <h2>Автоматический поиск: Jobicy</h2>
    <p>Публичный источник международных удалённых вакансий. Импортируются свежие Frontend и AI позиции без указанного ограничения региона (Anywhere). Это не гарантирует возможность найма из конкретной страны. Зарплата сохраняется в описании в исходной валюте и периоде. Проверьте условия и актуальность перед откликом.</p>
    <div className="detail"><strong>Последняя синхронизация</strong><p>Попытка: {dateLabel(info?.attempted_at)} · Следующий запрос: {dateLabel(info?.next_at)}</p><p>Результат: {info?.state==="success"?"Успешно":info?.state==="error"?"Ошибка":info?.state==="unknown"?"Неизвестен (старый или незавершённый запрос)":info?.state==="never"?"Ещё не запускалась":"Загрузка…"}</p>{info?.last_result&&<><p>Получено: {info.last_result.received??"—"} · Подходят: {info.last_result.matched} · Добавлено: {info.last_result.added} · Дубли: {info.last_result.duplicates}</p>{info.last_result.error&&<p role="alert">{info.last_result.error} {info.last_result.http_status??""} {info.last_result.network_error??""}</p>}{Object.entries(info.last_result.excluded??{}).map(([k,v])=><p key={k}>{excludedLabels[k]??k}: {v}</p>)}</>}{statusError&&<p role="alert">{statusError}</p>}</div><button className="secondary" onClick={()=>void loadStatus()}>Обновить статус</button> <button className="primary" disabled={busy||info?.cooldown===true} onClick={sync}>{busy?"Получение вакансий…":"Получить вакансии"}</button>
    {message&&<div className="notice" role="status">{message}</div>}
    <p>Источник: <a href="https://jobicy.com" target="_blank" rel="noreferrer">Jobicy</a>. Один запуск в час, без автоматической отправки откликов.</p>
  </section>;
}
