"use client";
import {useEffect,useState} from "react";

export const reasonLabels:Record<string,string>={not_stated:"Не сообщена",experience:"Недостаток опыта",skills:"Навыки / стек",salary:"Зарплатные ожидания",location:"География / формат",language:"Язык",position_closed:"Вакансия закрыта",other:"Другая явная причина"};
type Metrics={applications:number;responses:number;interviews:number;rejections:number;offers:number;without_recorded_response:number;unknown_applied_date:number;median_recorded_response_hours:number|null;timed_responses:number;responses_pct:number|null;interviews_pct:number|null;rejections_pct:number|null;offers_pct:number|null};
type Group=Metrics&{key:string};
type Report={days:number;total:Metrics;by_track:Group[];by_source:Group[];rejection_reasons:Record<string,number>;undated_excluded:number};
const names:Record<string,string>={frontend:"Frontend",ai:"AI Engineer",unknown:"Не определено",hh:"HH",habr:"Хабр Карьера",trudvsem:"Работа России",jobicy:"Jobicy",wwr:"We Work Remotely",getmatch:"getmatch"};
const pct=(v:number|null)=>v===null?"—":v.toLocaleString("ru-RU")+"%";
function GroupTable({title,groups}:{title:string;groups:Group[]}){
  return <div><h4>{title}</h4><div className="tableWrap"><table><thead><tr><th>Группа</th><th>Отклики</th><th>Ответы</th><th>Собеседования</th><th>Отказы</th><th>Офферы</th></tr></thead><tbody>{groups.map(g=><tr key={g.key}><td>{names[g.key]??g.key}</td><td>{g.applications}</td><td>{g.responses} ({pct(g.responses_pct)})</td><td>{g.interviews} ({pct(g.interviews_pct)})</td><td>{g.rejections} ({pct(g.rejections_pct)})</td><td>{g.offers} ({pct(g.offers_pct)})</td></tr>)}</tbody></table></div>{groups.length===0&&<p>Нет данных за выбранный период.</p>}</div>
}
export default function AnalyticsPanel({revision}:{revision:number}){
  const [days,setDays]=useState(0);
  const [report,setReport]=useState<Report|null>(null);
  const [error,setError]=useState("");
  useEffect(()=>{
    const controller=new AbortController();
    async function load(){
      try{
        const res=await fetch("/api/agent/tracker/analytics?days="+days,{cache:"no-store",signal:controller.signal});
        const data=await res.json();
        if(!res.ok)throw new Error(typeof data.detail==="string"?data.detail:JSON.stringify(data.detail));
        if(!controller.signal.aborted){setReport(data);setError("");}
      }catch(e){if(!controller.signal.aborted)setError(e instanceof Error?e.message:"Не удалось загрузить аналитику");}
    }
    void load();const timer=setInterval(()=>void load(),15000);
    return()=>{controller.abort();clearInterval(timer);};
  },[days,revision]);
  const m=report?.days===days?report.total:null;
  return <section className="detail"><h3>Эффективность откликов</h3>
    <label>Период по дате регистрации отклика<select value={days} onChange={e=>setDays(Number(e.target.value))}><option value={0}>Всё время</option><option value={7}>7 дней</option><option value={30}>30 дней</option><option value={90}>90 дней</option></select></label>
    {error&&<p role="alert">{error}</p>}
    {!m?<p>Загрузка…</p>:<>
      <div className="metrics">{[["Отклики",String(m.applications)],["Ответы",pct(m.responses_pct)],["Собеседования",pct(m.interviews_pct)],["Офферы",pct(m.offers_pct)]].map(([l,v])=><div key={l} className="metric"><span>{l}</span><strong>{v}</strong></div>)}</div>
      <p>Без зафиксированного ответа: {m.without_recorded_response} · Отказы: {m.rejections} ({pct(m.rejections_pct)})</p>
      <p>Медиана между регистрацией отклика и первого ответа: {m.median_recorded_response_hours===null?"—":m.median_recorded_response_hours+" ч"} (измерено для {m.timed_responses}). Это время записи событий, не фактическая скорость работодателя.</p>
      <p>Без известной даты регистрации: {days?report!.undated_excluded+" исключено из периода":m.unknown_applied_date}. Каждый отклик считается один раз; события могут пересекаться (например, собеседование, затем отказ). Недавние отклики ещё могут получить ответ.</p>
      <GroupTable title="По направлениям" groups={report!.by_track}/>
      <GroupTable title="По источникам вакансий" groups={report!.by_source}/>
      <h4>Причины отказов</h4>
      <p>Только причины, подтверждённые при разборе письма. Для остальных отказов причина не установлена.</p>
      {Object.keys(report!.rejection_reasons).length===0?<p>Отказов нет.</p>:Object.entries(report!.rejection_reasons).map(([k,v])=><p key={k}>{reasonLabels[k]??k}: {v}</p>)}
    </>}
  </section>
}
