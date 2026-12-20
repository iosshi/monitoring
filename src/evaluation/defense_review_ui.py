"""Standalone UI. All content drawn from the packet is inserted as plain text."""
PAGE = r"""<!doctype html>
<html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Мониторинг · независимая оценка</title>
<style>
*{box-sizing:border-box}body{font:16px/1.5 system-ui;margin:0;background:#f2f5f5;color:#16333e}
main{max-width:980px;margin:auto;padding:20px}header,nav,.row{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
header,nav{justify-content:space-between}h1{font-size:25px;margin:8px 0}h2{font-size:17px;margin:0 0 8px}
p{margin:8px 0}small,summary{color:#415e65}section,details.help{border:1px solid #d6e1e0;border-radius:14px;background:white;padding:16px;margin:12px 0}
button,.import{font:inherit;border:1px solid #90a9ae;background:white;color:#154655;border-radius:9px;padding:8px 12px;cursor:pointer}
button:hover,.import:hover{border-color:#007364}button.on,.primary{background:#096555;color:white}
button:disabled{opacity:.55;cursor:default}.grid{display:grid;grid-template-columns:1fr 1fr;gap:14px}
article{padding:12px;background:#eff5f5;border-radius:10px;min-width:0;overflow-wrap:anywhere}pre{white-space:pre-wrap}
progress{width:100%;accent-color:#096555}textarea{width:100%;font:inherit;border:1px solid #98aaad;border-radius:8px;padding:6px}
#proposal{background:#fff5dc;padding:10px;white-space:pre-wrap}#message{color:#a83b0b;font-weight:600}
#start{max-width:700px;margin:5vh auto}#status{font-size:14px;color:#435761}summary{cursor:pointer}
fieldset{border:0;padding:0;margin:8px 0}legend{font-weight:600;margin-bottom:4px}
@media(max-width:650px){.grid{grid-template-columns:1fr}main{padding:10px}button{font-size:14px}}
</style>
<main>
<header><b id="brand"></b><div class="row"><label class="import">Загрузить JSON<input type="file" id="file" accept=".json" hidden></label><button id="save">Скачать копию</button></div></header>
<div id="status"></div><div role="alert" id="message"></div>
<section id="start"><h1 id="title"></h1><div id="intro"></div>
<p>Работайте самостоятельно. Никому не показывайте ответы до завершения обеих анкет. Не вводите имена и личные данные.</p>
<p>Сначала пройдите четыре учебных примера. Они не входят в оценку. Затем можно делать перерывы. Для переноса между компьютерами скачайте копию и загрузите её в той же форме.</p>
<button class="primary" id="begin">Начать</button></section>
<div id="work" hidden>
<progress id="progress"></progress>
<nav><b id="counter"></b><button id="pause">Пауза</button></nav>
<details class="help"><summary>Правила оценки</summary><div id="rules"></div></details>
<section><p id="criteria"></p><div class="grid" id="pair"></div><p id="proposal" hidden></p></section>
<section><div id="questions"></div><label for="note">Комментарий или конкретное исправление</label>
<textarea rows="2" maxlength="700" id="note"></textarea>
<p id="lesson" hidden></p>
<nav><button id="prev">Назад</button><button class="primary" id="next">Дальше</button></nav>
</section></div>
<section id="finish" hidden><h1>Анкета заполнена</h1><p>Скачайте итоговый JSON и передайте его организатору. Сохраните исходную копию до завершения проверки.</p><button id="download" class="primary">Скачать ответы</button></section>
</main>
<script>
"use strict";
const d=__DATA__, $=id=>document.getElementById(id), key='review-'+d.token, out=d.stage==='output', total=d.cards.length;
let state={token:d.token,stage:d.stage,person:d.person,answers:{},practice:{},pilot:true,index:0,complete:false}, active=false, last=0, shown=false;
const hint=out?'Проверьте предложенное действие, значения и пропущенные изменения. Если надо исправить решение, запишите что именно. Простой повтор сбора до срока отчёта можно оставить автоматике.':'Выберите действие по двум фрагментам страницы. Считайте, что до отчёта есть время на один повтор сбора. При недоступности к сроку отчёта нужен разбор.';
$('brand').textContent='Мониторинг   /   '+(out?'02   Проверка решения':'01   Сравнение страниц')+'   /   '+d.person;
$('title').textContent=total+' карточек · '+(out?'проверка решений':'независимая оценка');
$('rules').textContent=hint+' Вопрос о человеке касается необходимости вмешательства до отправки отчёта. «Нет» означает, что действие допустимо выполнить автоматически. «Не могу оценить» оставляет вопрос открытым. Отмечайте уверенность в собственной оценке. Время учитывается с открытия карточки до перехода, без пауз и скрытых вкладок.';
$('intro').textContent=$('rules').textContent;
function restore(x){
 if(x.token!==d.token||x.person!==d.person||x.stage!==d.stage||typeof x.pilot!=='boolean'||!x.practice||!x.answers||!Number.isInteger(x.index)||x.index<0||x.index>=(x.pilot?4:total))throw Error('Нужен JSON именно этой формы.');
 for(const k of [...Object.values(x.answers),...Object.values(x.practice)])if(!k||!Number.isFinite(k.seconds)||k.seconds<0)throw Error('Ошибка в данных времени.');
 state=x;
}
try{let saved=localStorage.getItem(key);if(saved){restore(JSON.parse(saved));$('begin').textContent='Продолжить'}}catch(e){$('message').textContent='Автосохранение недоступно. Скачивайте копии.'}
function save(){
 try{localStorage.setItem(key,JSON.stringify(state));$('status').textContent='Сохранено в этом браузере · '+Object.values(state.answers).filter(a=>a.done).length+' из '+total}
 catch(e){$('status').textContent='Нет локального сохранения. Скачайте копию перед перерывом.'}
}
function answer(){
 const k=state.pilot?state.index:d.cards[state.index].code;
 return (state.pilot?state.practice:state.answers)[k]??={seconds:0};
}
function tick(){
 const now=performance.now();if(active&&last)answer().seconds+=(now-last)/1000;
 last=active&&!document.hidden?now:0;
}
document.addEventListener('visibilitychange',()=>{tick();save()});
window.addEventListener('pagehide',()=>{tick();save()});
setInterval(()=>{if(active){tick();save()}},5000);
function download(){
 tick();save();const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(state,null,2)],{type:'application/json'}));
 a.download=d.stage+'-'+d.person+(state.complete?'':'-draft')+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1500)
}
$('save').onclick=$('download').onclick=download;
$('file').onchange=async e=>{
 try{const result=JSON.parse(await e.target.files[0].text());
 if(!confirm('Заменить текущие ответы данными из файла?'))return;
 restore(result);active=false;last=0;save();openCard()}
 catch(err){$('message').textContent=err.message}finally{e.target.value=''}
};
function elm(parent,tag,text){const el=document.createElement(tag);el.textContent=text||'';parent.appendChild(el);return el}
function openCard(){
 $('message').textContent='';$('start').hidden=true;$('finish').hidden=!state.complete;$('work').hidden=state.complete;
 active=!state.complete;shown=false;if(!active){last=0;save();return}
 last=performance.now();const n=state.index,p=d.pilot[n];
 const card=state.pilot?{before:[p[0]],after:[p[1]],criteria:['Цена меняется на 5% и более, меняется наличие или условие продажи.']}:d.cards[n];
 $('progress').max=state.pilot?4:total;$('progress').value=n+1;
 $('counter').textContent=(state.pilot?'Тренировка':card.code)+'  ·  '+(n+1)+' / '+$('progress').max;
 $('criteria').textContent=card.criteria.join('. ');$('pair').replaceChildren();
 for(const [name,[text,raw]] of [['Было',card.before],['Стало',card.after]]){
 const box=elm($('pair'),'article');elm(box,'h2',name);elm(box,'div',text);
 if(raw){const details=elm(box,'details');elm(details,'summary','Фрагмент HTML');elm(details,'pre',raw)}
 }
 $('proposal').hidden=!out;
 if(out){const r=card.proposal;$('proposal').textContent='Предложение системы · '+(state.pilot?p[2]:[r.action,...r.changes,'Значения в ответе: '+(Object.entries(r.snapshot).map(([k,v])=>k+' — '+v).join(', ')||'нет')].join('\n'))}
 const a=answer();$('questions').replaceChildren();
 for(const [name,title,choices] of [['action',out?'Что сделать с решением?':'Как поступить?',d.actions],['need','Нужен ли человек?',d.needs],['reason','Главная причина',d.reasons],['confidence','Уверенность в оценке',d.confidence]]){
 const f=elm($('questions'),'fieldset');elm(f,'legend',title);const row=elm(f,'div');row.className='row';
 for(const choice of choices){const b=elm(row,'button',choice);b.classList.toggle('on',a[name]===choice);b.setAttribute('aria-pressed',String(a[name]===choice));
 b.onclick=()=>{a[name]=choice;a.done=false;for(const q of row.children){q.classList.toggle('on',q===b);q.setAttribute('aria-pressed',String(q===b))}save()}}
 }
 $('note').value=a.note||'';$('lesson').hidden=true;$('prev').disabled=!n;
 $('next').textContent=state.pilot?'Показать пояснение':n===total-1?'Завершить':'Сохранить и дальше';
 save();window.scrollTo(0,0)
}
$('begin').onclick=openCard;
$('pause').onclick=()=>{tick();active=false;last=0;save();$('work').hidden=true;$('start').hidden=false;$('begin').textContent='Продолжить'};
$('note').oninput=()=>{answer().note=$('note').value;answer().done=false;save()};
$('prev').onclick=()=>{tick();state.index--;openCard()};
$('next').onclick=()=>{
 const a=answer();
 if(!a.action||!a.reason||!a.need||!a.confidence){alert('Выберите ответ во всех четырёх группах.');return}
 if((a.action==='Исправить'||a.reason==='Другое')&&!a.note?.trim()){alert('Добавьте комментарий или исправление.');return}
 tick();a.done=true;
 if(state.pilot&&!shown){shown=true;$('lesson').textContent=d.pilot[state.index][3];$('lesson').hidden=false;$('next').textContent=state.index===3?'К основной анкете':'Следующий пример';save();return}
 if(state.pilot&&state.index===3){state.pilot=false;state.index=0}
 else if(!state.pilot&&state.index===total-1){const missing=d.cards.findIndex(c=>!state.answers[c.code]?.done);if(missing<0){state.complete=true}else state.index=missing}
 else state.index++;
 openCard()
}
</script></html>"""

