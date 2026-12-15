"use client";
import {useEffect,useState} from "react";

type Candidate={id:string;title:string;company:string;url:string|null;score:number};
type Item=Candidate&{recipient:string;evidence:string;letter:string;subject:string;filename:string;resume_id:string;resume_sha256:string;resume_language:string;approval_token:string};
type Journal={job_id:string;title:string|null;company:string|null;recipient:string;state:string;created_at:string;message_id:string};
type Result={id:string;state:string;message:string};
type Data={items:Item[];blocked:(Candidate&{reason:string})[];limits:{daily_limit:number;min_score:number};max_batch:number;used:number;remaining:number;journal:Journal[]};
const reasons:Record<string,string>={score:"Ниже минимальной оценки",stale:"Требуется свежая AI-оценка",platform_only:"Отклик через площадку",company_unknown:"Компания неизвестна",no_contact:"Нет явного адреса для резюме",ambiguous_contact:"Несколько адресов — уточните вручную",recipient_recent:"На этот адрес уже была попытка за 24 часа",resume:"Нет единственной подходящей версии PDF",package:"Не удалось подготовить пакет"};
const states:Record<string,string>={accepted:"Принято SMTP",uncertain:"Результат неясен — проверьте отправленные",pending:"Попытка зарегистрирована — проверьте отправленные",error:"Ошибка",not_attempted:"Не отправлялось"};
async function request<T>(path:string,body?:object):Promise<T>{
  const response=await fetch("/api/agent/"+path,{cache:"no-store",...(body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})});
  const data=await response.json();
  if(!response.ok)throw new Error(typeof data.detail==="string"?data.detail:JSON.stringify(data.detail));
  return data;
}
function safeUrl(url:string|null){
  try{const p=new URL(url??"");return p.protocol==="https:"&&!p.username&&!p.password?p.href:null;}catch{return null;}
}
const errorText=(e:unknown)=>e instanceof Error?e.message:"Неизвестная ошибка";
export default function OutgoingPanel({revision,onChange}:{revision:number;onChange:()=>void}){
  const [data,setData]=useState<Data|null>(null);
  const [selected,setSelected]=useState<Record<string,string>>({});
  const [confirmed,setConfirmed]=useState(false);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  const [results,setResults]=useState<Result[]>([]);
  useEffect(()=>{
    let alive=true;
    setSelected({});setConfirmed(false);
    request<Data>("outgoing").then(d=>{if(alive){setData(d);setError("");}}).catch(e=>{if(alive)setError(errorText(e));});
    return()=>{alive=false;};
  },[revision]);
  const chosen=(data?.items??[]).filter(i=>selected[i.id]===i.approval_token);
  const cap=Math.min(data?.remaining??0,data?.max_batch??0);
  function toggle(item:Item,checked:boolean){
    setConfirmed(false);
    setSelected(old=>{
      const next={...old};
      if(!checked)delete next[item.id];
      else if(chosen.length<cap&&!chosen.some(i=>i.recipient.toLowerCase()===item.recipient.toLowerCase()))next[item.id]=item.approval_token;
      return next;
    });
  }
  async function send(){
    if(!confirmed||!chosen.length||chosen.length>cap)return;
    if(!window.confirm("Отправить "+chosen.length+" выбранных откликов через Gmail?"))return;
    setBusy(true);setError("");setResults([]);
    try{
      const r=await request<{results:Result[]}>("outgoing/send",{selected:chosen.map(i=>({id:i.id,approval_token:i.approval_token})),confirmed:true});
      setResults(r.results);
    }catch(e){setError(errorText(e)+" Проверьте журнал и папку отправленных перед повторной попыткой.");}
    finally{setSelected({});setConfirmed(false);setBusy(false);onChange();}
  }
  return <section className="panel"><h2>Очередь исходящих откликов</h2>
    <p>Пакеты из последней AI-очереди. Адрес должен быть явно указан для подачи резюме в описании. Проверьте оригинал вакансии, актуальность, страну найма, адрес, письмо и PDF. Автоматической отправки нет.</p>
    {error&&<p role="alert">{error}</p>}
    {data&&<div className="metrics"><div className="metric"><span>Готовы к проверке</span><strong>{data.items.length}</strong></div><div className="metric"><span>Попыток за 24 часа</span><strong>{data.used}/{data.limits.daily_limit}</strong></div><div className="metric"><span>Минимальный AI-балл</span><strong>{data.limits.min_score}</strong></div></div>}
    {!data&&<p>Загрузка…</p>}
    {data?.items.length===0&&<p>Нет готовых пакетов. Запустите AI-очередь и проверьте причины исключения ниже.</p>}
    {data?.items.map(i=>{
      const checked=selected[i.id]===i.approval_token;
      const duplicate=chosen.some(x=>x.id!==i.id&&x.recipient.toLowerCase()===i.recipient.toLowerCase());
      return <article className="detail stack" key={i.id}>
        <strong>{i.title} · {i.score}/100</strong><small>{i.company} · {i.id}</small>
        {safeUrl(i.url)&&<a href={safeUrl(i.url)!} target="_blank" rel="noreferrer">Проверить оригинал вакансии ↗</a>}
        <p>Получатель: <strong>{i.recipient}</strong></p><p className="preserve">Фрагмент источника: {i.evidence}</p>
        <p>Резюме: {i.filename} ({i.resume_language}) · SHA-256: {i.resume_sha256.slice(0,12)}…</p>
        <p>Тема: {i.subject}</p><p className="preserve">{i.letter}</p>
        <label className="check"><input type="checkbox" checked={checked} disabled={busy||(!checked&&(chosen.length>=cap||duplicate))} onChange={e=>toggle(i,e.target.checked)}/> Проверил адрес, условия найма, текст и локальный PDF; включить в группу</label>
      </article>
    })}
    {!!chosen.length&&<div className="detail stack"><strong>Выбрано: {chosen.length} из {cap}</strong><label className="check"><input type="checkbox" checked={confirmed} disabled={busy} onChange={e=>setConfirmed(e.target.checked)}/> Подтверждаю отправку всех выбранных резюме указанным получателям</label><button className="primary" disabled={busy||!confirmed||chosen.length>cap} onClick={()=>void send()}>{busy?"Отправка…":"Отправить выбранные ("+chosen.length+")"}</button></div>}
    {!!results.length&&<div className="detail"><strong>Результат группы</strong>{results.map(r=><p key={r.id}>{r.id}: {states[r.state]??r.state} · {r.message}</p>)}</div>}
    {!!data?.blocked.length&&<><h3>Не готовы к рассылке ({data.blocked.length})</h3>{data.blocked.map(b=><div className="detail" key={b.id}><strong>{b.title} · {b.score}/100</strong><p>{reasons[b.reason]??b.reason}</p>{safeUrl(b.url)&&<a href={safeUrl(b.url)!} target="_blank" rel="noreferrer">Открыть источник ↗</a>}</div>)}</>}
    <h3>Журнал последних 100 попыток</h3>
    <div className="tableWrap"><table><thead><tr><th>Вакансия</th><th>Получатель</th><th>Результат</th><th>Время UTC</th></tr></thead><tbody>{data?.journal.map(j=><tr key={j.job_id}><td>{j.title??j.job_id}<small>{j.company}</small></td><td>{j.recipient}</td><td>{states[j.state]??j.state}</td><td>{j.created_at}</td></tr>)}</tbody></table></div>
  </section>;
}
