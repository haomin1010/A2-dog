'use strict';
function initial(s){
  document.body.classList.remove('loading');
  review=s.replay;
  document.body.classList.toggle('review',review);
  $('product').onerror=()=>show('product',false);
  if(s.robot_image){$('product').src='/ui/robot.png';show('product',true)}
  for(const id of ['seek','replayMap','mapReview','playback','replaySteps','seeLog'])show(id,review);
  for(const id of ['manual','noVideo','capture','emergency','chat','miniMap','verify','go','clear'])show(id,!review);
  if(review){
    document.title='三号 · 历史实测回放 | A2 控制台';
    text('simulation','历史回放 · 只读');text('camSource','历史记录');
    text('feedTitle','巡航记录');text('layerName','点云底图');
    $('camera').setAttribute('aria-label','实测轨迹回放');
    $('layers').disabled=!mapView.grid?.points?.length;
    document.querySelector('.voice').hidden=true;
    document.querySelector('.details .run-buttons').hidden=true;
    const legend=document.createElement('div');legend.className='legend legendMini';
    legend.innerHTML='<span>实测</span><span>规划</span><span>当前位置</span><span>423</span>';
    $('camera').append(legend);
  }
}
let initialized=false;
async function poll(){
  let delay=300;
  try{
    const s=await request('/api/state?since='+seq+'&session='+encodeURIComponent(session)+'&trail='+encodeURIComponent(trailKey),{},1400);
    if(session&&session!==s.session){
      // Never turn an open historical review into a live control tab.
      if(review!==s.replay){throw Error('页面来源已切换，请手动刷新')}
      $('dialog').close();events.length=0;seq=0;clearTrail();
      $('feed').replaceChildren();mapView.load(null);$('message').value='';
    }
    session=s.session;lastState=s;lastSeen=Date.now();
    if((mapView.grid?.id||null)!==(s.layout_id||null)){
      clearTrail();mapView.load(null);
      if(s.layout_id){
        const data=await request('/api/map?id='+encodeURIComponent(s.layout_id));
        if(data.id!==s.layout_id)throw Error('地图已改变，重新核对');
        mapView.load(data);
      }
    }
    if(!initialized){initial(s);initialized=true}
    if(review){
      const archive=await request('/api/replay');
      if(archive.layout.id!==mapView.grid?.id)throw Error('回放地图版本不一致');
      show('noVideo',false);
      player=playback(archive,metrics,rows=>events.push(...rows));
      return;
    }
    syncTrail(s);
    for(const ev of s.events){if(ev.seq>seq){append(ev);seq=ev.seq}}
    if($('dialog').open&&$('ok')&&(!s.online||!s.can_command)&&$('explain')?.dataset.command){
      $('dialog').close();toast('连接已失效，未提交指令');
    }
    if(page==='history'&&s.events.length)drawLogs();
    renderLive(s);
  }catch(e){
    delay=1300;
    lastState={online:false,body:{}};
    if(!review){
      mapView.load(null);clearTrail();
      if(initialized)renderLive(lastState);
      text('simulation','连接中断');text('noVideo','大屏连接中断，正在重试');
    }else{text('noVideo','回放不可用，正在重试');show('noVideo',true)}
    if(e.message.includes('手动刷新')){toast(e.message);return}
  }
  setTimeout(poll,delay);
}
function refresh(){
  if(player)player.update();
  else if(lastState&&!review)renderLive(lastState);
}
$('cameraImage').onerror=()=>{
  $('cameraImage').hidden=true;
  clearTimeout(connTimer);
  connTimer=setTimeout(()=>{if(lastState?.video&&!review)$('cameraImage').src='/stream?retry='+Date.now()},1800);
};
$('types').innerHTML=Object.entries({all:'全部',heard:'指令',plan:'规划',step:'执行',result:'结果',collision:'423',error:'异常',vision:'视觉'}).map(([k,v])=>'<button data-kind="'+k+'">'+v+'</button>').join('');
all('[data-kind]').forEach(b=>b.onclick=()=>{filter=b.dataset.kind;$('events').scrollTop=0;drawLogs()});
$('query').oninput=()=>{$('events').scrollTop=0;drawLogs()};
$('newest').onclick=()=>$('events').scrollTop=0;
$('clear').onclick=()=>confirmAction('清空本页记录？','只影响本次浏览器显示，服务器记录不变。','清空显示',()=>{
  events.length=0;$('feed').replaceChildren();drawLogs();
});
$('export').onclick=()=>download(new Blob([JSON.stringify({sessionType:review?'archive':'dashboard',
    map:mapView.grid?.id,events:matches()},null,2)],{type:'application/json'}),'A2-'+Date.now()+'.json');
$('meter').innerHTML='<i></i>'.repeat(12);
$('layers').onclick=()=>{
  if(review){
    const o=mapView.options;mapView.setOptions({...o,layer:!o.layer});$('layers').setAttribute('aria-pressed',!o.layer);
  }else{
    layers=!layers;$('layers').setAttribute('aria-pressed',layers);refresh();
    if(layers&&$('bearing').hidden)toast('有有效定位、视频和导航目标时显示方位箭头与直线距离，不代表实际通行路径');
  }
};
$('capture').onclick=async()=>{
  try{
    const res=await fetch('/snap.jpg',{cache:'no-store'});
    if(!res.ok||res.headers.get('content-type')!=='image/jpeg')throw Error();
    download(await res.blob(),'A2-'+Date.now()+'.jpg');
  }catch{toast('没有可用的新鲜画面')}
};
$('focus').onclick=()=>focusMode(!document.body.classList.contains('focused'));
$('fullscreen').onclick=async()=>{
  try{if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen()}
  catch{toast('浏览器不支持全屏，可使用 F11')}
};
document.addEventListener('fullscreenchange',()=>changeButton('fullscreen',document.fullscreenElement?'退出全屏':'全屏显示',document.fullscreenElement?'shrink':'expand'));
$('settings').onclick=settings;$('simulation').onclick=status;
$('keys').onclick=()=>modal('快捷键','<div class="kv">聚焦输入<kbd>/</kbd></div><div class="kv">放大或还原画面<kbd>F</kbd></div><div class="kv">关闭弹窗或还原画面<kbd>Esc</kbd></div>');
$('close').onclick=()=>$('dialog').close();
$('examples').onclick=examples;
$('channel').onclick=()=>{show('choices',$('choices').hidden);$('channel').setAttribute('aria-expanded',!$('choices').hidden)};
all('[data-mode]').forEach(b=>b.onclick=()=>{channelMode(b.dataset.mode);refresh();$('message').focus()});
document.addEventListener('click',e=>{if(!e.target.closest('.choice')&&!$('choices').hidden)channelMode(channel)});
$('chat').onsubmit=e=>{
  e.preventDefault();
  const v=$('message').value.trim();
  if(!v)return examples();
  if(channel==='vision')post(v,true);else dispatch(v);
};
$('point').onchange=refresh;
$('miniMap').onclick=$('enlarge').onclick=()=>goPage('navigation');
$('seeLog').onclick=()=>goPage('history');
all('[data-page]').forEach(b=>b.onclick=()=>goPage(b.dataset.page));
all('[data-cmd]').forEach(b=>b.onclick=()=>dispatch(b.dataset.cmd));
$('toggle').onclick=$('mapToggle').onclick=e=>dispatch(e.currentTarget.dataset.command);
$('end').onclick=$('mapEnd').onclick=()=>confirmCommand('取消任务',lastState?.body?.nav?.busy
  ?'取消后不能继续原任务。底层导航可能仍暂停，需要操作端释放并重新定位后才能接新目标。若只想暂时停车，请返回并选择暂停任务。'
  :'取消剩余步骤，不再继续原任务。请核对停止回执。');
$('go').onclick=()=>confirmCommand('去'+$('point').value,'将按机载导航执行。换点会替换原目标，请先核对周边与定位。');
$('append').onclick=()=>confirmCommand('修改后续，去'+$('point').value,'保留当前目的地，替换其后的所有步骤，仍保持暂停。');
$('undo').onclick=()=>dispatch('放弃修改');
$('verify').onclick=()=>dispatch('检查一下我在哪');
$('emergency').onclick=()=>post('/damp');
document.addEventListener('keydown',e=>{
  if(e.repeat||e.isComposing||e.altKey||e.ctrlKey||e.metaKey||$('dialog').open)return;
  if(e.key==='Escape'){focusMode(false);channelMode(channel);document.activeElement.blur();return}
  if(e.target.matches('input,select,textarea'))return;
  if(e.key==='/'&&!review&&!document.body.classList.contains('focused')){e.preventDefault();goPage('overview');$('message').focus()}
  if(e.key.toLowerCase()==='f'&&page==='overview')$('focus').click();
});
all('#manual button,.details button,#chat input,#chat button').forEach(b=>{
  if(!b.matches('.actions button,#toggle,#end,#mapToggle,#mapEnd,#go,#verify,#append,#undo,#message,.send'))return;
  b.disabled=true;
});
const offline=$('archive');
if(offline){
  const a=JSON.parse(offline.textContent);
  mapView.load(a.layout);
  initial({replay:true});
  if(a.robot){$('product').src=a.robot;show('product',true)}
  player=playback(a,metrics,rows=>events.push(...rows));
}else poll();
