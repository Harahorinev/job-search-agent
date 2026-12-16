"use client";
import {useEffect,useState} from "react";
type Source={source:string;stored:number;active:number;excluded:number;needs_details:number;eligible:number;assessed:number;above_threshold:number;above_outgoing_threshold:number;queued:number;frontend_above_threshold:number;ai_above_threshold:number;email_ready:number;applications:number;responses:number;interviews:number;offers:number};
type Stage={source:string;runs:number;received:number;received_runs:number;added:number;duplicates:number;errors:number};
type Report={updated_at:number|null;min_score:number;outgoing_min_score:number;email_ready_available:boolean;sources:Source[];import_stages:Stage[]};
const names:Record<string,string>={hh:"HH.ru",getmatch:"Getmatch",habr:"Хабр Карьера",trudvsem:"Работа России",jobicy:"Jobicy",wwr:"We Work Remotely",greenhouse:"Greenhouse",lever:"Lever",ashby:"Ashby",career_boards:"Карьерные доски",gmail:"Gmail (HH / Getmatch)",unknown:"Неизвестный"};
export default function SourceQuality({revision}:{revision:number}){
  const [data,setData]=useState<Report|null>(null);
  const [error,setError]=useState("");
  useEffect(()=>{
    const controller=new AbortController();
    fetch("/api/agent/sources/quality",{cache:"no-store",signal:controller.signal})
      .then(async r=>{const d=await r.json();if(!r.ok)throw new Error(typeof d.detail==="string"?d.detail:"Ошибка отчёта");return d as Report;})
      .then(d=>{if(!controller.signal.aborted){setData(d);setError("");}})
      .catch(e=>{if(!controller.signal.aborted)setError(String(e.message??e));});
    return()=>controller.abort();
  },[revision]);
  return <section className="panel"><h2>Полезность источников</h2>
    <p>Оценивайте источники по подходящим вакансиям и подтверждённым результатам, а не по объёму сырой выдачи.</p>
    {error&&<p role="alert">{error}</p>}
    {data?<><p>AI-снимок: {data.updated_at?new Date(data.updated_at*1000).toLocaleString("ru-RU"):"ещё нет"}. Проходной балл: {data.min_score}. Порог рассылки: {data.outgoing_min_score}.</p>
      <div className="tableWrap"><table><thead><tr><th>Источник</th><th>В базе</th><th>Без описания</th><th>После фильтра</th><th>AI оценено</th><th>Проходной балл</th><th>Frontend (история) / Fullstack AI</th><th>Балл для рассылки</th><th>С письмом в очереди</th><th>Email-пакеты</th><th>Отклики</th><th>Интервью</th><th>Офферы</th></tr></thead><tbody>
      {[...data.sources].sort((a,b)=>b.above_threshold-a.above_threshold||b.interviews-a.interviews||b.eligible-a.eligible).map(s=><tr key={s.source}><td>{names[s.source]??s.source}</td><td>{s.stored}</td><td>{s.needs_details}</td><td>{s.eligible}</td><td>{s.assessed}</td><td>{s.above_threshold}</td><td>{s.frontend_above_threshold} / {s.ai_above_threshold}</td><td>{s.above_outgoing_threshold}</td><td>{s.queued}</td><td>{data.email_ready_available?s.email_ready:"—"}</td><td>{s.applications}</td><td>{s.interviews}</td><td>{s.offers}</td></tr>)}</tbody></table></div>
      <small>AI-показатели относятся к актуальным записям последнего сохранённого снимка, а не ко всему рынку. Балл для рассылки не означает наличия email или готового PDF; email-пакеты — кандидаты к проверке, не отправленные отклики. Отклики и интервью — за всё время, только зарегистрированные в базе.</small>
      <h3>Импорт за последние 20 циклов</h3><div className="tableWrap"><table><thead><tr><th>Этап</th><th>Циклы</th><th>Получено записей</th><th>Добавлено</th><th>Дубли</th><th>Ошибки</th></tr></thead><tbody>{data.import_stages.map(s=><tr key={s.source}><td>{names[s.source]??s.source}</td><td>{s.runs}</td><td>{s.received_runs?s.received:"—"}</td><td>{s.added}</td><td>{s.duplicates}</td><td>{s.errors}</td></tr>)}</tbody></table></div>
      <small>Полученные записи могут повторяться в разных запросах и циклах. Gmail и карьерные доски показаны как общие этапы импорта, без вымышленного разделения статистики.</small>
    </>:<p>Загрузка отчёта…</p>}
  </section>;
}
