"use client";
import {useEffect,useState} from "react";
type Resume={id:string;label:string;filename:string;track:string;language:string;available:boolean;recommended:boolean};
type Overview={resumes:Resume[];letter_saved:boolean;relevant_verified_skills:string[];track:string;language:string};
type Preview={subject:string;letter:string;filename:string;fingerprint:string;resume_id:string;resume_language:string;resume_track:string};
async function request<T>(path:string,body?:object,signal?:AbortSignal):Promise<T>{
  const res=await fetch("/api/agent/"+path,{cache:"no-store",signal,...(body===undefined?{}:{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})});
  const data=await res.json();
  if(!res.ok)throw new Error(typeof data.detail==="string"?data.detail:JSON.stringify(data.detail));
  return data;
}
const errorText=(e:unknown)=>e instanceof Error?e.message:"Неизвестная ошибка";
export default function ApplicationPack({id,revision,onChange}:{id:string;revision:number;onChange:()=>void}){
  const path="jobs/"+encodeURIComponent(id)+"/package";
  const [data,setData]=useState<Overview|null>(null);
  const [selected,setSelected]=useState("");
  const [preview,setPreview]=useState<Preview|null>(null);
  const [recipient,setRecipient]=useState("");
  const [confirmed,setConfirmed]=useState(false);
  const [busy,setBusy]=useState(false);
  const [blocked,setBlocked]=useState(false);
  const [notice,setNotice]=useState("");
  const [error,setError]=useState("");
  useEffect(()=>{
    const controller=new AbortController();
    setPreview(null);setConfirmed(false);setData(null);setError("");
    request<Overview>(path,undefined,controller.signal).then(d=>{
      if(!controller.signal.aborted){setData(d);setSelected(s=>d.resumes.some(r=>r.id===s&&r.available)?s:(d.resumes.find(r=>r.recommended)?.id??""));}
    }).catch(e=>{if(!controller.signal.aborted)setError(errorText(e));});
    return()=>controller.abort();
  },[path,revision]);
  async function prepare(){
    setBusy(true);setError("");setNotice("");setPreview(null);setConfirmed(false);
    try{setPreview(await request<Preview>(path+"?resume_id="+encodeURIComponent(selected)));}
    catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  async function send(){
    if(!preview||!confirmed||busy||blocked)return;
    setBusy(true);setError("");setNotice("");setConfirmed(false);
    // If the HTTP response is lost, do not offer a blind retry.
    setBlocked(true);
    try{
      const r=await request<{state:string;message:string}>(path+"/send",{resume_id:preview.resume_id,fingerprint:preview.fingerprint,recipient:recipient.trim(),confirmed:true});
      setNotice(r.state==="accepted"?"SMTP принял письмо. Доставка и прочтение не подтверждены.":"Результат SMTP неизвестен. Проверьте отправленные письма; повтор запрещён.");
      onChange();
    }catch(e){setError(errorText(e)+". Проверьте историю отправки и обновите карточку перед дальнейшими действиями.");}
    finally{setBusy(false);}
  }
  return <section className="detail stack"><h3>Комплект для отклика</h3>
    <p>Используется выбранный вами PDF без изменения содержания. Сохраните проверенное письмо как черновик.</p>
    {error&&<p role="alert">{error}</p>}
    {notice&&<p role="status">{notice}</p>}
    {data&&<>
      <p>Подтверждённые навыки, встречающиеся в описании: {data.relevant_verified_skills.join(", ")||"Не найдено"}. Это подсказка для ручной адаптации резюме.</p>
      {data.resumes.length===0?<p>Добавьте локальные PDF в resumes.local и настройте resumes в config.local.json.</p>:<>
        <label>Версия резюме<select value={selected} disabled={busy||blocked} onChange={e=>{setSelected(e.target.value);setPreview(null);setConfirmed(false);}}><option value="">Выберите PDF</option>{data.resumes.map(r=><option key={r.id} value={r.id} disabled={!r.available}>{r.label} · {r.track}/{r.language}{r.recommended?" · рекомендовано":""}{r.available?"":" · файл недоступен"}</option>)}</select></label>
        <button className="secondary" disabled={busy||blocked||!selected||!data.letter_saved} onClick={()=>void prepare()}>Подготовить комплект</button>
      </>}
      {!data.letter_saved&&<p>Сначала сохраните сопроводительное письмо.</p>}
    </>}
    {preview&&<>
      <p><strong>Тема:</strong> {preview.subject}</p><p><strong>PDF:</strong> {preview.filename} ({preview.resume_track}/{preview.resume_language})</p>
      <p className="preserve">{preview.letter}</p>
      <a href={"/api/agent/"+path+"/download?"+new URLSearchParams({resume_id:preview.resume_id,fingerprint:preview.fingerprint})}>Скачать ZIP и проверить PDF</a>
      <label>Проверенный email работодателя<input type="email" value={recipient} disabled={busy||blocked} maxLength={320} onChange={e=>{setRecipient(e.target.value);setConfirmed(false);}} placeholder="hr@company.example"/></label>
      <label className="check"><input type="checkbox" checked={confirmed} disabled={busy||blocked} onChange={e=>setConfirmed(e.target.checked)}/> Проверил PDF, письмо и получателя. Разрешаю отправить именно этот отклик.</label>
      <button className="primary" disabled={busy||blocked||!confirmed||!recipient.trim()} onClick={()=>void send()}>Отправить по email</button>
    </>}
  </section>
}
