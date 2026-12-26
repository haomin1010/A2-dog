'use strict';
function playback(data, render, loadLogs) {
  const {frames,legs,plans,alerts,cells,start}=data;
  $('camSource').textContent=new Date(start).toLocaleDateString('zh-CN',{timeZone:'Asia/Shanghai',month:'long',day:'numeric'});
  $('camSource').title=data.label || '实测回放';
  const end=frames.at(-1)[0], positions=frames.map(r=>[r[1],r[2]]);
  const stamp=s=>new Date(start+s*1000).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
  const duration=t=>[Math.floor(t/60),Math.floor(t%60)].map(n=>String(n).padStart(2,'0')).join(':');
  const index=(arr,t)=>arr.findLastIndex(r=>r[0]<=t);
  const signals=alerts.map(([t])=>{
    const ix=Math.max(0,index(frames,t));
    return [t,positions[ix]];
  });
  const list=[];
  function event(sec,kind,text){list.push({sec,kind,text,t:stamp(sec)})}
  event(0,'info','开始巡航 · '+data.layout.topology+' · '+legs.length+' 段');
  for(const [t,n] of legs)event(t,'result','已到达 '+n);
  for(const [t,path] of plans)event(t,'plan','机载规划更新 · '+path.length+' 个轨迹点');
  for(const [t,[x,y]] of signals)event(t,'collision','423 · 规划碰撞风险　约 ('+x.toFixed(2)+', '+y.toFixed(2)+') m');
  event(end,'info','记录结束 · '+legs.length+' 段到达，'+alerts.length+' 条 423 提示');
  list.sort((a,b)=>a.sec-b.sec);
  loadLogs(list);
  let playing=false,time=0,last=0,animation,prevFeed;
  const buttons=legs.map(([t,target],i)=>{
    const b=document.createElement('button');
    b.textContent=target.replace('号点','');b.title='跳到前往 '+target+' 的路段';
    b.onclick=()=>seek((legs[i-1]?.[0]||0)+.02);return b;
  });
  $('replaySteps').replaceChildren(...buttons);
  function update(){
    const i=Math.max(0,index(frames,time)),[,x,y,yaw]=frames[i];
    const k=index(legs,time)+1, destination=legs[k]?.[1];
    const path=plans[index(plans,time)];
    const plan=destination&&path&&path[0]>(legs[k-1]?.[0]??-Infinity)?path[1]:[];
    const hit=signals.filter(([t])=>t<=time).map(([,p])=>p);
    const battery=cells[index(cells,time)]?.[1];
    const feed=list.filter(e=>e.sec<=time);
    if(prevFeed!==feed.length){
      $('feed').replaceChildren(...feed.slice(-4).map(eventRow));
      $('feed').scrollTop=$('feed').scrollHeight;
      prevFeed=feed.length;
    }
    $('clock').textContent=stamp(time);
    $('fps').textContent='实测回放';
    $('elapsed').textContent=duration(time)+' / '+duration(end);
    $('seek').value=$('mapSeek').value=time;
    $('play').textContent=$('mapPlay').textContent=playing?'Ⅱ　暂停':time>=end?'重新播放':'▶　播放';
    buttons.forEach((b,j)=>{b.className=j<k?'passed':j===k?'current':''});
    const pose={x,y,yaw};
    render({pose,destination,trace:positions.slice(0,i+1),alerts:hit,plan,battery,
            phase:playing?'回放中':time>=end?'回放结束':'回放暂停',step:k,total:legs.length,stamp:stamp(time)});
  }
  function stop(){playing=false;cancelAnimationFrame(animation)}
  function seek(t){stop();time=Math.max(0,Math.min(end,t));update()}
  function tick(now){
    if(now-last<50){animation=requestAnimationFrame(tick);return}
    time+=Math.min(250,now-last)/1000*Number($('rate').value);last=now;
    if(time>=end){seek(end);return}
    update();
    animation=requestAnimationFrame(tick);
  }
  function toggle(){
    if(playing){stop();update();return}
    if(time>=end)time=0;
    playing=true;last=performance.now();animation=requestAnimationFrame(tick);
  }
  for(const id of ['seek','mapSeek']){
    $(id).max=end;$(id).oninput=e=>seek(Number(e.target.value));
  }
  $('play').onclick=$('mapPlay').onclick=toggle;
  $('showAll').onclick=()=>seek(end);
  $('jumpAlert').disabled=!alerts.length;
  $('jumpAlert').onclick=()=>seek((alerts.find(([s])=>s>time+.01)||alerts[0])[0]);
  document.addEventListener('visibilitychange',()=>{if(document.hidden)stop();update()});
  // Keep the initial view deterministic. Archives may specify a moment of interest.
  seek(data.previewTime??0);
  return {seek,update,toggle,stop};
}
