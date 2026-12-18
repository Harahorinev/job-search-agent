"use client";
import {useEffect,useState,type FormEvent} from "react";
type Lead={id:string;title:string;company:string|null;url:string|null;description:string|null;track:string;score:number;source:string;title_known:boolean;title_focus:boolean;salary_from:number|null;salary_to:number|null;currency:string|null;gross:number|null};
type Data={items:Lead[];total:number;counts:Record<string,number>;offset:number;limit:number};
const names:Record<string,string>={all:"Все",hh:"HH.ru",getmatch:"Getmatch",habr:"Хабр Карьера"};
async function request<T>(path:string,body?:object,signal?:AbortSignal):Promise<T>{
  const res=await fetch("/api/agent/"+path,{cache:"no-store",signal,...(body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})});
  const data=await res.json();
  if(!res.ok)throw new Error(typeof data.detail==="string"?data.detail:JSON.stringify(data.detail));
  return data;
}
function safeUrl(raw:string|null){try{const p=new URL(raw??"");return p.protocol==="https:"&&!p.username&&!p.password?p.href:null;}catch{return null;}}
const err=(e:unknown)=>e instanceof Error?e.message:"Неизвестная ошибка";
function Editor({lead,onChange}:{lead:Lead;onChange:()=>void}){
  const [title,setTitle]=useState(lead.title_known?lead.title:"");
  const [company,setCompany]=useState(lead.company??"");
  const [desc,setDesc]=useState("");
  const [from,setFrom]=useState(lead.currency==="RUR"||lead.currency==="RUB"?String(lead.salary_from??""):"");
  const [to,setTo]=useState(lead.currency==="RUR"||lead.currency==="RUB"?String(lead.salary_to??""):"");
  const [gross,setGross]=useState(lead.gross===1?"gross":lead.gross===0?"net":"unknown");
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  async function submit(e:FormEvent<HTMLFormElement>){
    e.preventDefault();setBusy(true);setError("");
    try{
      await request("jobs/"+encodeURIComponent(lead.id)+"/description",{title:title.trim(),company:company.trim()||undefined,description:desc.trim(),...(from||to?{salary_from:from?Number(from):null,salary_to:to?Number(to):null,gross:gross==="unknown"?null:gross==="gross"}:{})});
      onChange();
    }catch(e){setError(err(e));}finally{setBusy(false);}
  }
  async function skip(){
    if(!window.confirm("Исключить эту вакансию из дальнейшей обработки?"))return;
    setBusy(true);setError("");
    try{await request("jobs/"+encodeURIComponent(lead.id)+"/status",{status:"skipped",note:"Не подходит после ручной проверки",confirmed:true});onChange();}
    catch(e){setError(err(e));}finally{setBusy(false);}
  }
  return <article className="detail stack"><strong>{lead.title}</strong><small>{names[lead.source]??lead.source} · {lead.title_focus?"Целевое название":"Требуется проверка направления"} · {lead.id}</small>
    {safeUrl(lead.url)&&<a href={safeUrl(lead.url)!} target="_blank" rel="noreferrer">Открыть оригинал вакансии ↗</a>}
    {lead.description&&<details><summary>Полученный анонс (не полное описание)</summary><p className="preserve">{lead.description}</p></details>}
    <form className="stack" onSubmit={submit}>
      <label>Название из оригинала<input required maxLength={300} value={title} onChange={e=>setTitle(e.target.value)}/></label>
      <label>Компания<input maxLength={300} value={company} onChange={e=>setCompany(e.target.value)}/></label>
      <div className="filters"><label>Зарплата от, ₽<input type="number" min={1} max={100000000} value={from} onChange={e=>setFrom(e.target.value)}/></label><label>Зарплата до, ₽<input type="number" min={1} max={100000000} value={to} onChange={e=>setTo(e.target.value)}/></label><label>Налог<select value={gross} onChange={e=>setGross(e.target.value)}><option value="unknown">Не указано</option><option value="net">На руки</option><option value="gross">До налога</option></select></label></div>
      <small>Заполняйте суммы только для явно указанной рублёвой зарплаты в месяц. Не пересчитывайте иностранные суммы.</small>
      <label>Полное описание из оригинала<textarea rows={7} minLength={30} maxLength={28000} required value={desc} onChange={e=>setDesc(e.target.value)} placeholder="Обязанности, требования, условия, локация и формат работы"/></label>
      <div className="actions"><button className="primary" disabled={busy||!title.trim()||desc.trim().length<30}>{busy?"Сохранение…":"Сохранить для AI-анализа"}</button><button type="button" className="secondary" disabled={busy} onClick={()=>void skip()}>Не подходит</button></div>
    </form>{error&&<p role="alert">{error}</p>}
  </article>;
}
export default function LeadInbox({revision,onChange,onQueue}:{revision:number;onChange:()=>void;onQueue:()=>void}){
  const [source,setSource]=useState("all");
  const [offset,setOffset]=useState(0);
  const [data,setData]=useState<Data|null>(null);
  const [open,setOpen]=useState<string|null>(null);
  const [error,setError]=useState("");
  useEffect(()=>{
    const controller=new AbortController();
    request<Data>("leads?source="+source+"&offset="+offset+"&limit=30",undefined,controller.signal).then(d=>{
      if(!controller.signal.aborted){if(offset&&d.total<=offset){setOffset(Math.max(0,offset-30));return;}setData(d);setError("");}
    }).catch(e=>{if(!controller.signal.aborted)setError(err(e));});
    return()=>controller.abort();
  },[source,offset,revision]);
  return <section className="panel"><h2>Вакансии, которым нужно описание</h2><p>Все необработанные лиды HH, Getmatch и Хабр Карьеры, независимо от последнего AI-цикла. Сначала показываются целевые названия. Откройте оригинал и внесите фактические данные; затем запустите AI-анализ.</p>
    <div className="actions"><label>Площадка<select value={source} onChange={e=>{setSource(e.target.value);setOffset(0);setOpen(null);setData(null);}}>{Object.entries(names).map(([v,n])=><option key={v} value={v}>{n}{v!=="all"&&data?" ("+(data.counts[v]??0)+")":""}</option>)}</select></label><button className="secondary" onClick={onQueue}>Перейти к AI-очереди</button></div>
    {error&&<p role="alert">{error}</p>}
    {data?<><p>Ожидают уточнения: {data.total}</p>{data.items.map(lead=>open===lead.id?<div key={lead.id}><button className="secondary" onClick={()=>setOpen(null)}>Свернуть</button><Editor lead={lead} onChange={()=>{setOpen(null);onChange();}}/></div>:<article className="detail" key={lead.id}><strong>{lead.title}</strong><small>{names[lead.source]} · {lead.company||"Компания не указана"} · {lead.title_focus?"Целевое название":"Проверить"}</small><div className="actions"><button className="secondary" onClick={()=>setOpen(lead.id)}>Уточнить</button>{safeUrl(lead.url)&&<a href={safeUrl(lead.url)!} target="_blank" rel="noreferrer">Оригинал ↗</a>}</div></article>)}
    {!data.total&&<p>Нет вакансий, ожидающих уточнения.</p>}
    <div className="actions"><button className="secondary" disabled={!offset} onClick={()=>{setOpen(null);setOffset(Math.max(0,offset-30));}}>Назад</button><button className="secondary" disabled={offset+30>=data.total} onClick={()=>{setOpen(null);setOffset(offset+30);}}>Далее</button></div></>:<p>Загрузка…</p>}
  </section>;
}
