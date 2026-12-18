"use client";
import {useEffect,useState} from "react";

type Settings={interval_minutes:number;limit:number;min_score:number;per_track:number;jobicy:boolean;trudvsem:boolean;habr:boolean;wwr:boolean;career_boards:boolean;habr_details:boolean;habr_details_limit:number;gmail_label:string;replies_label:string;classify_replies:boolean;prepare_reply_drafts:boolean};
type SavedSettings={settings:Omit<Settings,"gmail_label"|"replies_label">&{gmail_label:string|null;replies_label:string|null};saved:boolean};
type Status={active:boolean;stopping:boolean;running_cycle:boolean;next_at:number|null;error:string|null};
type Run={id:number;started:number;finished:number|null;state:string;report:{sources?:Record<string,{added?:number;received?:number;cooldown?:boolean;errors?:{query?:string;error:string;http_status?:number;network_error?:string;detail?:string}[]}>;ai?:{assessed:number;queued:number;cache_hits:number;new_attempts?:number;needs_details?:number;remaining?:number;prefiltered?:Record<string,number>};errors?:{stage:string;error:string}[]}};
async function request<T>(path:string,body?:object):Promise<T>{
  const res=await fetch("/api/agent/"+path,{cache:"no-store",...(body?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}:{})});
  const data=await res.json();
  if(!res.ok)throw new Error(typeof data.detail==="string"?data.detail:JSON.stringify(data.detail));
  return data;
}
const date=(v:number|null)=>v==null?"—":new Date(v*1000).toLocaleString("ru-RU");
const errorText=(e:unknown)=>e instanceof Error?e.message:"Неизвестная ошибка";
export default function SchedulerPanel(){
  const [settings,setSettings]=useState<Settings>({interval_minutes:180,limit:0,min_score:70,per_track:3,jobicy:true,trudvsem:false,habr:false,wwr:false,career_boards:false,habr_details:false,habr_details_limit:5,gmail_label:"",replies_label:"",classify_replies:false,prepare_reply_drafts:false});
  const [status,setStatus]=useState<Status|null>(null);
  const [runs,setRuns]=useState<Run[]>([]);
  const [busy,setBusy]=useState(false);
  const [ready,setReady]=useState(false);
  const [notice,setNotice]=useState("");
  const [error,setError]=useState("");
  async function load(){
    try{const [s,r]=await Promise.all([request<Status>("scheduler"),request<Run[]>("scheduler/runs")]);setStatus(s);setRuns(r);}
    catch(e){setError(errorText(e));}
  }
  useEffect(()=>{
    let alive=true;
    async function restore(){
      try{
        const r=await request<SavedSettings>("scheduler/settings");
        if(alive){
          setSettings({...r.settings,career_boards:r.settings.career_boards??false,classify_replies:r.settings.classify_replies??false,prepare_reply_drafts:r.settings.prepare_reply_drafts??false,gmail_label:r.settings.gmail_label??"",replies_label:r.settings.replies_label??""});
          setNotice(r.saved?"Сохранённые настройки загружены.":"Используются настройки по умолчанию.");
          setReady(true);
        }
      }catch(e){if(alive)setError(errorText(e));}
    }
    void restore();void load();const timer=setInterval(()=>void load(),5000);
    return()=>{alive=false;clearInterval(timer);};
  },[]);
  const payload=()=>({...settings,gmail_label:settings.gmail_label.trim()||null,replies_label:settings.replies_label.trim()||null});
  async function save(){
    setBusy(true);setError("");setNotice("");
    try{await request<SavedSettings>("scheduler/settings",payload());setNotice("Настройки сохранены локально.");}
    catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  async function action(kind:"start"|"stop",once=false){
    setBusy(true);setError("");
    try{setStatus(await request<Status>("scheduler/"+kind,kind==="start"?{...payload(),once}:{}));if(kind==="start")setNotice("Настройки сохранены локально.");await load();}
    catch(e){setError(errorText(e));}finally{setBusy(false);}
  }
  const valid=Number.isInteger(settings.interval_minutes)&&settings.interval_minutes>=60&&settings.interval_minutes<=1440&&Number.isInteger(settings.limit)&&settings.limit>=0&&settings.limit<=200&&Number.isInteger(settings.min_score)&&settings.min_score>=0&&settings.min_score<=100&&Number.isInteger(settings.per_track)&&settings.per_track>=1&&settings.per_track<=50;
  return <section className="panel"><h2>Автономный режим</h2><p>Импорт → полные описания → AI-анализ → сохранение очереди. Без отправки откликов. Работает, пока запущен один процесс backend.</p>
    <div className="detail"><strong>{status?.stopping?"Остановка после текущего запроса/источника":status?.running_cycle?"Идёт обработка":status?.active?"Планировщик активен":status?"Остановлен":"Загрузка…"}</strong><p>Следующий запуск: {date(status?.next_at??null)}</p>{status?.error&&<p role="alert">{status.error}</p>}</div>
    <div className="stack">
      <label className="check"><input type="checkbox" checked={settings.jobicy} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,jobicy:e.target.checked}))}/> Jobicy</label>
      <label className="check"><input type="checkbox" checked={settings.trudvsem} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,trudvsem:e.target.checked}))}/> Работа России (экспериментально)</label>
      <label className="check"><input type="checkbox" checked={settings.habr} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,habr:e.target.checked}))}/> Хабр Карьера (RSS, экспериментально)</label>
      <label className="check"><input type="checkbox" checked={settings.habr_details} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,habr_details:e.target.checked}))}/> Хабр Карьера — полные описания (до 5 в час, требуется разрешение в локальном профиле)</label>
      {settings.habr_details&&<label>Карточек за цикл<select value={settings.habr_details_limit} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,habr_details_limit:Number(e.target.value)}))}>{[1,2,3,4,5].map(n=><option key={n} value={n}>{n}</option>)}</select></label>}
      <label className="check"><input type="checkbox" checked={settings.wwr} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,wwr:e.target.checked}))}/> We Work Remotely — прежний Frontend-источник (отключён в Fullstack AI)</label>
      <label className="check"><input type="checkbox" checked={settings.career_boards} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,career_boards:e.target.checked}))}/> Карьерные страницы компаний — Greenhouse / Lever / Ashby (worldwide, раз в 6 часов)</label>
      <label>Ярлык Gmail (необязательно, требуется настройка IMAP)<input value={settings.gmail_label} maxLength={80} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,gmail_label:e.target.value}))} placeholder="JobAgent"/></label>
      <label>Ярлык Gmail для ответов работодателей (отдельный)<input value={settings.replies_label} maxLength={80} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,replies_label:e.target.value}))} placeholder="JobReplies"/></label>
      <label className="check"><input type="checkbox" checked={settings.classify_replies} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,classify_replies:e.target.checked}))}/> AI-классификация импортированных ответов (до 10 за цикл)</label>
      <label className="check"><input type="checkbox" checked={settings.prepare_reply_drafts} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,prepare_reply_drafts:e.target.checked}))}/> Подготовить нейтральные черновики ответов (до 10 за цикл, после классификации)</label>
      <label className="check"><input type="checkbox" checked={settings.limit===0} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,limit:e.target.checked?0:30}))}/> Оценить все доступные вакансии</label>
      <div className="filters">{([["interval_minutes","Интервал, минут",60,1440],["limit","Новых AI-оценок",1,200],["min_score","Минимальный AI-балл",0,100],["per_track","Максимум писем",1,50]] as const).filter(([k])=>k!=="limit"||settings.limit!==0).map(([k,label,min,max])=><label key={k}>{label}<input type="number" min={min} max={max} value={Number.isNaN(settings[k])?"":settings[k]} disabled={!ready||status?.active||busy} onChange={e=>setSettings(s=>({...s,[k]:e.target.valueAsNumber}))}/></label>)}</div>
      <div className="actions"><button className="secondary" disabled={!ready||!status||busy||status.active||!valid} onClick={()=>void save()}>Сохранить настройки</button><button className="primary" disabled={!ready||!status||busy||status.active||!valid} onClick={()=>action("start")}>Запустить по расписанию</button><button className="secondary" disabled={!ready||!status||busy||status.active||!valid} onClick={()=>action("start",true)}>Один цикл</button><button className="secondary" disabled={!status?.active||busy||status.stopping} onClick={()=>action("stop")}>Остановить</button></div>
    </div>
    {notice&&<p role="status">{notice}</p>}
    {error&&<p role="alert" className="notice">{error}</p>}
    <h3 style={{marginTop:24}}>Журнал последних 20 циклов</h3>
    {runs.length===0&&<p>Запусков пока нет.</p>}
    {runs.map(r=><article className="detail" key={r.id}><strong>#{r.id} · {r.state==="success"?"Успешно":r.state==="partial"?"С ошибками":r.state==="stopped"?"Остановлен":"Начат (при перезапуске мог быть прерван)"}</strong><small>{date(r.started)} — {date(r.finished)}</small>{Object.entries(r.report.sources??{}).map(([name,s])=><div key={name}><p>{name}: {s.cooldown?"Интервал ещё не закончился":"Добавлено "+(s.added??"—")+", получено "+(s.received??"—")}</p>{s.errors?.map((e,i)=><p key={i} role="alert">{e.query??name}: {e.error} {e.http_status??""} {e.network_error??""} {e.detail??""}</p>)}</div>)}{r.report.ai&&<p>AI: оценено {r.report.ai.assessed}, в очереди {r.report.ai.queued}, новых запросов анализа {r.report.ai.new_attempts??"—"}, кеш {r.report.ai.cache_hits}, ожидают описания: {r.report.ai.needs_details??"—"}, не обработано из-за лимита: {r.report.ai.remaining??"—"}, исключено до AI: {Object.values(r.report.ai.prefiltered??{}).reduce((a,b)=>a+b,0)}</p>}{r.report.errors?.map((e,i)=><p key={i} role="alert">{e.stage}: {e.error}</p>)}</article>)}
  </section>;
}
