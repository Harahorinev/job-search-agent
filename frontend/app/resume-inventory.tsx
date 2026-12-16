"use client";
import {useEffect,useState} from "react";

type Resume={id:string;label:string;filename:string;track:string;language:string;available:boolean;error:string|null};
type Inventory={resumes:Resume[];versions:{track:string;language:string;available:boolean}[];all_four_available:boolean;all_available?:boolean;candidate_mode?:string|null};
const names:Record<string,string>={frontend:"Frontend",ai:"Fullstack AI Developer / AI Engineer",ru:"RU",en:"EN"};
const errors:Record<string,string>={missing:"Файл не найден",size:"Пустой файл или больше 15 МБ",pdf_header:"Неверный заголовок PDF"};
export default function ResumeInventory({revision}:{revision:number}){
  const [inventory,setInventory]=useState<Inventory|null>(null);
  const [error,setError]=useState("");
  useEffect(()=>{
    const controller=new AbortController();
    setError("");setInventory(null);
    async function load(){
      try{
        const res=await fetch("/api/agent/resumes",{cache:"no-store",signal:controller.signal});
        const data=await res.json();
        if(!res.ok)throw new Error(typeof data.detail==="string"?data.detail:JSON.stringify(data.detail));
        if(!controller.signal.aborted)setInventory(data);
      }catch(e){if(!controller.signal.aborted)setError(e instanceof Error?e.message:"Не удалось проверить резюме");}
    }
    void load();
    return()=>controller.abort();
  },[revision]);
  return <section className="panel" style={{marginBottom:16}}>
    <h2>Локальные резюме</h2><p>Проверяются настройки, наличие файлов, размер и заголовок PDF. Содержание не отправляется модели или на сервер в интернете.</p>
    {error&&<p role="alert">{error}</p>}
    {!inventory&&!error&&<p>Проверка…</p>}
    {inventory&&<>
      {inventory.candidate_mode==="fullstack_ai"&&<p><strong>Единый профиль:</strong> Fullstack AI Developer / AI Engineer · RU и EN</p>}
      <p role="status">{(inventory.all_available??inventory.all_four_available)?"Все необходимые версии доступны.":"Не все необходимые версии настроены или доступны."}</p>
      <div className="metrics">{inventory.versions.map(v=><div className="metric" key={v.track+v.language}><span>{names[v.track]} · {names[v.language]}</span><strong>{v.available?"Готово":"Нет"}</strong></div>)}</div>
      <div className="tableWrap"><table><thead><tr><th>Версия</th><th>Файл</th><th>Проверка</th></tr></thead><tbody>{inventory.resumes.map(r=><tr key={r.id}><td>{r.label}<small>{r.id}</small></td><td>{r.filename}</td><td>{r.available?"Доступен":errors[r.error??""]??"Недоступен"}</td></tr>)}</tbody></table></div>
      <p>Если файл отсутствует, проверьте resumes.local и config.local.json, затем нажмите «Обновить». Проверка заголовка не заменяет просмотр PDF перед откликом.</p>
    </>}
  </section>;
}
