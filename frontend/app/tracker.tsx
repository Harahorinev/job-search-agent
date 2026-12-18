"use client";
import {useEffect,useState,type FormEvent} from "react";
import AnalyticsPanel,{reasonLabels} from "./analytics";

type Application={id:string;title:string;company:string|null;url:string|null;track:string;status:string;applied_at:string|null;last_event_at:string|null;last_note:string|null};
type Classification={kind:string;evidence:string;summary:string;next_action:string;suggested_status:string|null};
const kinds:Record<string,string>={interview:"Приглашение на собеседование",rejection:"Отказ",test_task:"Тестовое задание",question:"Уточняющие вопросы",offer:"Оффер",acknowledgment:"Подтверждение получения",other:"Другое",unclear:"Неоднозначный ответ"};
const matchLabels:Record<string,string>={thread:"Совпадение ID отправленного письма",vacancy_link:"Прямая ссылка на вакансию",title_company:"Совпадение названия и компании (предположение)",conflict:"Противоречивые совпадения — проверьте вручную"};
type Draft={body:string;language:"ru"|"en";source:string;updated_at:string|null};
type ReviewedDraft=Draft&{id:string;subject:string;sender:string};
type Reply={id:string;subject:string;sender:string;excerpt:string;received_at:string;suggested_job_id:string|null;classification?:Classification|null;match_basis?:string|null;draft?:Draft|null};
type Data={applications:Application[];replies:Reply[];reviewed_drafts?:ReviewedDraft[]};
const labels:Record<string,string>={applied:"Отклик отправлен / ответ без решения",rejected:"Отказ",interview:"Собеседование",offer:"Оффер"};
async function request<T>(path:string,body?:object,signal?:AbortSignal):Promise<T>{
  const res=await fetch("/api/agent/"+path,{cache:"no-store",signal,...(body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})});
  const data=await res.json();
  if(!res.ok)throw new Error(typeof data.detail==="string"?data.detail:JSON.stringify(data.detail));
  return data;
}
const errorText=(e:unknown)=>e instanceof Error?e.message:"Неизвестная ошибка";
function DraftEditor({ident,initial,disabled=false}:{ident:string;initial:Draft|null|undefined;disabled?:boolean}){
  const [language,setLanguage]=useState<"ru"|"en">(initial?.language??"ru");
  const [body,setBody]=useState(initial?.body??"");
  const [context,setContext]=useState("");
  const [saved,setSaved]=useState<Draft|null>(initial??null);
  const [dirty,setDirty]=useState(false);
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState("");
  useEffect(()=>{
    if(initial&&!dirty&&!busy&&(!saved||saved.body!==initial.body||saved.language!==initial.language||saved.source!==initial.source)){
      setSaved(initial);setBody(initial.body);setLanguage(initial.language);
    }
  },[initial?.body,initial?.language,initial?.source,initial?.updated_at]);
  async function generate(){
    setBusy(true);setNotice("");
    try{
      const r=await request<{draft:Draft}>("tracker/replies/"+ident+"/draft",{language,context,preview:true});
      setBody(r.draft.body);setDirty(true);
      setNotice(r.draft.source==="ai"?"AI-вариант подготовлен. Проверьте и сохраните.":"Использован нейтральный шаблон. Проверьте и сохраните.");
    }catch(e){setNotice(errorText(e));}finally{setBusy(false);}
  }
  async function save(){
    setBusy(true);setNotice("");
    try{
      const r=await request<{draft:Draft}>("tracker/replies/"+ident+"/draft/save",{language,body});
      setSaved(r.draft);setBody(r.draft.body);setDirty(false);setNotice("Черновик сохранён локально.");
    }catch(e){setNotice(errorText(e));}finally{setBusy(false);}
  }
  async function copy(){
    try{await navigator.clipboard.writeText(body);setNotice("Текст скопирован. Отправьте его вручную после проверки.");}
    catch(e){setNotice(errorText(e));}
  }
  return <div className="detail stack"><strong>Черновик ответа рекрутеру</strong>
    <small>Никаких автоматических отправок. Проверьте оригинал и все факты.</small>
    <label>Язык<select value={language} disabled={busy||disabled} onChange={e=>{setLanguage(e.target.value as "ru"|"en");setDirty(true);}}><option value="ru">Русский</option><option value="en">English</option></select></label>
    <label>Уточнения для AI (необязательно)<textarea rows={2} maxLength={2000} value={context} disabled={busy||disabled} onChange={e=>setContext(e.target.value)} placeholder="Например, фактический опыт или удобные варианты времени. Не вводите секреты."/></label>
    <button className="secondary" type="button" disabled={busy||disabled} onClick={()=>{if(!dirty||!body.trim()||window.confirm("Заменить несохранённый текст новым вариантом?"))void generate();}}>{busy?"Обработка…":"Предложить AI-вариант"}</button>
    <label>Текст ответа<textarea rows={5} maxLength={4000} value={body} disabled={busy||disabled} onChange={e=>{setBody(e.target.value);setDirty(true);}}/></label>
    <div className="actions"><button type="button" className="secondary" disabled={busy||disabled||!body.trim()} onClick={()=>void save()}>Сохранить черновик</button><button type="button" className="secondary" disabled={busy||disabled||!body.trim()} onClick={()=>void copy()}>Копировать текст</button></div>
    {saved&&!dirty&&<small>Сохранён локально · {saved.source==="template"?"шаблон":saved.source==="ai"?"AI":saved.source==="manual"?"редактирование":"резервный шаблон"}</small>}
    {dirty&&<small>Есть несохранённые изменения. Сохраните черновик до завершения проверки письма.</small>}
    {notice&&<p role="status">{notice}</p>}
  </div>
}
function Review({reply,applications,onSaved}:{reply:Reply;applications:Application[];onSaved:()=>void}){
  const [job,setJob]=useState(reply.suggested_job_id??"");
  const [status,setStatus]=useState("");
  const [reason,setReason]=useState("not_stated");
  const [note,setNote]=useState("");
  const [confirmed,setConfirmed]=useState(false);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [localClassification,setLocalClassification]=useState<Classification|null>(null);
  const classification=reply.classification??localClassification;
  async function classify(){
    setBusy(true);setError("");
    try{
      const r=await request<{classification:Classification}>("tracker/replies/"+reply.id+"/classify",{});
      setLocalClassification(r.classification);
    }catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  async function save(dismiss=false){
    setBusy(true);setError("");
    try{await request("tracker/replies/"+reply.id,dismiss?{dismiss:true}:{job_id:job,status,note,confirmed,...(status==="rejected"?{reason}:{})});onSaved();}
    catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  return <article className="detail"><strong>{reply.subject}</strong><small>{reply.sender||"Отправитель неизвестен"} · {reply.received_at||"Дата неизвестна"}</small>
    <p className="preserve">{reply.excerpt||"Текстовая часть отсутствует — проверьте оригинал письма."}</p>
    {reply.match_basis&&matchLabels[reply.match_basis]&&<p className="muted">{matchLabels[reply.match_basis]}. Связь требует проверки.</p>}
    {classification?<div className="detail"><strong>AI-подсказка: {kinds[classification.kind]??classification.kind}</strong><p>{classification.summary}</p>{classification.evidence&&<p>Цитата: «{classification.evidence}»</p>}<p>Следующее действие: {classification.next_action}</p><small>Проверьте оригинал: модель может ошибаться, особенно если письмо обрезано.</small>{classification.suggested_status&&<div className="actions"><button type="button" className="secondary" disabled={busy} onClick={()=>{setStatus(classification.suggested_status!);setReason("not_stated");setConfirmed(false);}}>Использовать предложенный статус</button></div>}</div>:<button type="button" className="secondary" disabled={busy} onClick={()=>void classify()}>{busy?"Обработка…":"Классифицировать локальным AI"}</button>}
    <DraftEditor ident={reply.id} initial={reply.draft} disabled={busy}/>
    <form className="stack" onSubmit={(e)=>{e.preventDefault();void save();}}>
      <label>Подтверждённый отклик<select required value={job} onChange={e=>{setJob(e.target.value);setStatus("");setReason("not_stated");setConfirmed(false);}}><option value="">Выберите вакансию</option>{applications.map(a=><option key={a.id} value={a.id}>{a.company||"Компания неизвестна"} — {a.title} ({a.id})</option>)}</select></label>
      <label>Статус после ответа<select required value={status} onChange={e=>{setStatus(e.target.value);setReason("not_stated");setConfirmed(false);}}><option value="">Выберите статус</option>{Object.entries(labels).map(([v,l])=><option value={v} key={v}>{l}</option>)}</select></label>
      {status==="rejected"&&<label>Причина отказа (только явно сообщённая)<select value={reason} onChange={e=>{setReason(e.target.value);setConfirmed(false);}}>{Object.entries(reasonLabels).map(([v,l])=><option key={v} value={v}>{l}</option>)}</select></label>}
      <label>Что подтвердил работодатель / следующий шаг<textarea required maxLength={2000} value={note} onChange={e=>setNote(e.target.value)} rows={2}/></label>
      <label className="check"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/> Проверил оригинал письма и соответствие вакансии</label>
      <div className="actions"><button className="primary" disabled={busy||!job||!status||!note.trim()||!confirmed}>Сохранить ответ</button><button type="button" className="secondary" disabled={busy} onClick={()=>void save(true)}>Не относится к откликам</button></div>
    </form>{error&&<p role="alert">{error}</p>}
  </article>
}
export default function TrackerPanel({revision,onChange}:{revision:number;onChange:()=>void}){
  const [data,setData]=useState<Data|null>(null);
  const [file,setFile]=useState<File|null>(null);
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState("");
  const [error,setError]=useState("");
  const [filter,setFilter]=useState("");
  useEffect(()=>{
    const controller=new AbortController();
    async function load(){try{const d=await request<Data>("tracker",undefined,controller.signal);if(!controller.signal.aborted){setData(d);setError("");}}catch(e){if(!controller.signal.aborted)setError(errorText(e));}}
    void load();const timer=setInterval(()=>void load(),10000);
    return()=>{controller.abort();clearInterval(timer);};
  },[revision]);
  async function upload(e:FormEvent<HTMLFormElement>){
    e.preventDefault();if(!file)return;setBusy(true);setNotice("");
    try{
      if(file.size>2000000)throw new Error("Максимальный размер — 2 МБ");
      const bytes=new Uint8Array(await file.arrayBuffer());let raw="";
      for(let i=0;i<bytes.length;i+=8192)raw+=String.fromCharCode(...bytes.subarray(i,i+8192));
      const r=await request<{added:number;duplicates:number}>("tracker/import",{eml_base64:btoa(raw)});
      setNotice(r.added?"Письмо добавлено для проверки.":"Письмо уже импортировано.");onChange();
    }catch(e){setNotice(errorText(e));}finally{setBusy(false);}
  }
  return <section className="panel"><h2>Трекер откликов</h2><p>Только подтверждённые статусы. Письма не меняют статус автоматически.</p>
    {error&&<p role="alert">{error}</p>}
    <div className="metrics">{Object.entries(labels).map(([v,l])=><div className="metric" key={v}><span>{l}</span><strong>{data?data.applications.filter(a=>a.status===v).length:"—"}</strong></div>)}</div>
    <label>Статус<select value={filter} onChange={e=>setFilter(e.target.value)}><option value="">Все отклики</option>{Object.entries(labels).map(([v,l])=><option key={v} value={v}>{l}</option>)}</select></label>
    <div className="tableWrap"><table><thead><tr><th>Вакансия</th><th>Статус</th><th>Дата отклика (UTC)</th><th>Последнее событие / действие</th></tr></thead><tbody>{data?.applications.filter(a=>!filter||a.status===filter).map(a=><tr key={a.id}><td>{a.title}<small>{a.company||"—"} · {a.id}</small></td><td>{labels[a.status]}</td><td>{a.applied_at||"Неизвестна"}</td><td>{a.last_event_at||"—"}<p>{a.last_note||"—"}</p></td></tr>)}</tbody></table></div>
    {data?.applications.length===0&&<p>Пока нет подтверждённых откликов в локальной базе. Отметьте реальные отклики в разделе вакансий.</p>}
    <AnalyticsPanel revision={revision}/>
    <h3>Ответы работодателей ({data?.replies.length??"—"})</h3><p>Импортируйте отдельное письмо или настройте ярлык JobReplies в планировщике. Совпадение ссылки — только подсказка; сверяйте оригинал.</p>
    <form className="stack" onSubmit={upload}><label>Письмо EML<input type="file" accept=".eml,message/rfc822" required onChange={e=>setFile(e.target.files?.[0]??null)}/></label><button className="secondary" disabled={busy||!file}>{busy?"Импорт…":"Импортировать ответ"}</button></form>
    {notice&&<p role="status">{notice}</p>}
    {data?.replies.map(reply=><Review key={reply.id} reply={reply} applications={data.applications} onSaved={onChange}/>)}
    {!!data?.reviewed_drafts?.length&&<><h3>Черновики обработанных писем</h3>{data.reviewed_drafts.map(d=><article className="detail" key={d.id}><strong>{d.subject}</strong><small>{d.sender}</small><DraftEditor ident={d.id} initial={d}/></article>)}</>}
  </section>
}
