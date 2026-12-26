function updateMotion(){
  $('distance').textContent=Math.max(.1,length()-state.offset).toFixed(1)+' m';
  moveMarker(page==='navigation');
}
function draw(){
  document.body.dataset.state=state.status;
  $('mode').textContent=title();
  $('speed').innerHTML=(state.status==='running'?'0.30':'0.00')+'<small>m/s</small>';
  $('location').textContent=state.localized?'已定位':'未定位';
  $('camTarget').textContent=next(state.node)+' 号点';
  $('overlay').classList.toggle('off',!active()||!prefs.overlay);
  $('missionName').innerHTML=taskName()+'<span>'+statusText()+'</span>';
  $('progress').innerHTML=state.localized?'<b>'+pad(state.node)+'</b> / 14':'— / 14';
  $('progress').title='最近通过的点号 / 总点数';
  const toggle=state.status==='running'?icon('pause')+'暂停任务':icon('play')+
    (state.status==='paused'?'继续任务':state.status==='stopped'?'重置模拟':state.localized?'开始巡航':'模拟定位');
  for(const id of ['toggle','mapToggle']) if($(id).innerHTML!==toggle)$(id).innerHTML=toggle;
  for(const id of ['end','mapEnd']) $(id).disabled=!active();
  all('[data-cmd],#go,#verify').forEach(btn=>btn.disabled=state.status==='stopped');
  if(page==='overview')mapSVG(false);
  if(page==='navigation'){details();mapSVG(true)}
  if(page==='history')renderLogs();
  updateMotion();
}
function drawPrefs(){
  document.body.classList.toggle('quiet',prefs.quiet);
  $('listening').setAttribute('aria-pressed',prefs.listen);
  $('listenText').textContent=prefs.listen?'监听中':'未监听';
  $('layers').setAttribute('aria-pressed',prefs.overlay);
  $('overlay').classList.toggle('off',!active()||!prefs.overlay);
}
function setPage(id){
  if(document.body.classList.contains('focused'))setFocus(false);
  page=id;
  all('nav button').forEach(b=>{
    $(b.dataset.page).hidden=id!==b.dataset.page;
    if(id===b.dataset.page)b.setAttribute('aria-current','page');
    else b.removeAttribute('aria-current');
  });
  window.scrollTo(0,0);draw();
  if(page==='overview')$('feed').scrollTop=$('feed').scrollHeight;
}
function changeButton(id,label,glyph){
  $(id).title=label;$(id).setAttribute('aria-label',label);$(id).innerHTML=icon(glyph);
}
function setFocus(on){
  document.body.classList.toggle('focused',on);
  changeButton('focus',on?'还原画面':'放大画面',on?'minimize':'maximize');
}
function dialog(title,html){
  $('toast').hidden=true;
  $('dialogTitle').textContent=title;
  $('body').innerHTML=html;
  $('dialog').showModal();
}
function confirmDialog(title,content,label,yes){
  dialog(title,'<p></p><button class="primary" id="confirm"></button><button id="cancel" class="wide">取消</button>');
  $('body').firstChild.textContent=content;
  $('confirm').textContent=label;
  $('confirm').onclick=()=>{$('dialog').close();yes()};
  $('cancel').onclick=()=>$('dialog').close();
}
function resetDialog(cold=false){
  confirmDialog(cold?'切换至未定位场景？':'重新载入巡航场景？','当前模拟进度和本次记录会清空。此操作仅在浏览器内生效。','载入场景',()=>{
    setPage('overview');setChannel('text',false);$('message').value='';
    resetDemo(cold);toast(cold?'已载入未定位场景':'已重置巡航模拟');
  });
}
function configure(){
  const radios=[['overlay','相机路径叠加'],['listen','模拟语音监听'],['quiet','减少界面动效']];
  dialog('偏好设置',radios.map(([key,label])=>'<button class="setting" data-pref="'+key+'" aria-pressed="'+prefs[key]+'">'+label+'<span class="switch"></span></button>').join('')+
  '<label class="setting">巡航演示速度<select id="rate">'+[.25,.5,1,2].map(n=>'<option '+(n===prefs.rate?'selected':'')+' value="'+n+'">'+n+' ×</option>').join('')+'</select></label><hr><button class="wide" id="scene">切换演示场景</button><p class="muted">设置在当前页面内生效。监听状态和波形为示意，不会访问麦克风。</p>');
  all('[data-pref]').forEach(b=>b.onclick=()=>{const k=b.dataset.pref;prefs[k]=!prefs[k];b.setAttribute('aria-pressed',prefs[k]);drawPrefs()});
  $('rate').onchange=()=>prefs.rate=Number($('rate').value);
  $('scene').onclick=scenes;
}
function scenes(){
  dialog('本地模拟','<p>独立的交互样机，未连接 Linux 主机、麦克风或机器狗。画面为静态示意，路径、设备读数和指令反馈均为模拟数据。</p><p class="muted">选择一个场景开始体验。也可以在输入框右侧的闪电菜单中查看示例。</p><button id="patrolScene" class="wide">环线巡航 · 运行中</button><button id="coldScene" class="wide">冷启动 · 未定位</button>');
  $('patrolScene').onclick=()=>resetDialog();
  $('coldScene').onclick=()=>resetDialog(true);
}
function setChannel(m,focus=true){
  mode=m;$('choices').hidden=true;$('channel').setAttribute('aria-expanded','false');
  $('channelName').textContent=m==='vision'?'视觉问答':'文字指令';
  $('message').placeholder=m==='vision'?'询问示意画面，例如「前面有什么？」':'输入指令，例如「阿波罗，去 8 号点」';
  if(focus)$('message').focus();
}
function examples(){
  const qs=mode==='vision'?['前面有什么？','画面中有几个人？','右侧有几个锥桶？']:
    ['阿波罗，核实当前位置','阿波罗，你在一号点，请开启定位','阿波罗，去 8 号点','阿波罗，开始巡航','任务进度','暂停任务','修改后续，去 6 号点','继续任务','逆向巡航'];
  dialog(mode==='vision'?'视觉问答示例':'常用指令','<p class="muted">选择后会填入输入框，点击发送即可模拟。</p>'+qs.map(q=>'<button class="example"><span>'+q+'</span>'+icon('arrow')+'</button>').join(''));
  all('.example').forEach(b=>b.onclick=()=>{$('dialog').close();$('message').value=b.textContent;$('message').focus()});
}
function download(url,name){
  const link=document.createElement('a');link.href=url;link.download=name;link.click();
}
function matched(){
  const q=$('query').value.toLowerCase().trim();
  return logs.filter(e=>(logFilter==='all'||logFilter===e.kind)&&[e.text,e.label,e.at].join(' ').toLowerCase().includes(q));
}
function renderLogs(){
  const list=matched(),host=$('events'),scroll=host.scrollTop,prev=host.scrollHeight;
  host.replaceChildren(...list.map(row));
  if(!list.length)host.innerHTML='<p class="empty">没有符合条件的模拟记录</p>';
  if(scroll>20)host.scrollTop=scroll+host.scrollHeight-prev;
  $('count').textContent='本地模拟 · '+list.length+' 条记录';
  $('export').disabled=!list.length;
  all('#types button').forEach(b=>b.setAttribute('aria-pressed',logFilter===b.dataset.kind));
}
$('types').innerHTML=Object.entries({all:'全部',...labels}).map(([k,v])=>'<button data-kind="'+k+'">'+v+'</button>').join('');
all('#types button').forEach(b=>b.onclick=()=>{logFilter=b.dataset.kind;$('events').scrollTop=0;renderLogs()});
$('query').oninput=()=>{$('events').scrollTop=0;renderLogs()};
$('clear').onclick=()=>confirmDialog('清空本次记录？','这会清空本次模拟的完整日志和总览中的交互记录。当前任务继续运行。','清空记录',()=>{
  logs=[];$('feed').replaceChildren();renderLogs();toast('模拟记录已清空');
});
$('newest').onclick=()=>$('events').scrollTop=0;
$('export').onclick=()=>{
  const url=URL.createObjectURL(new Blob([JSON.stringify({source:'A2 本地模拟',events:matched()},null,2)],{type:'application/json'}));
  download(url,'A2-模拟记录-'+Date.now()+'.json');setTimeout(()=>URL.revokeObjectURL(url),5000);
};
$('meter').innerHTML=[5,10,16,9,20,14,23,10,17,8,14,6].map((n,i)=>'<i style="--size:'+n+'px;--delay:-'+(i*.39)+'s"></i>').join('');
$('listening').onclick=()=>{prefs.listen=!prefs.listen;drawPrefs();toast(prefs.listen?'模拟监听已开启，不采集声音':'模拟监听已关闭，仍可输入文字指令')};
$('layers').onclick=()=>{prefs.overlay=!prefs.overlay;drawPrefs();if(!active()&&prefs.overlay)toast('开始导航后显示路径')};
$('capture').onclick=()=>{download(document.querySelector('.lab').src,'A2-模拟前视图.png');toast('已请求保存模拟原图，不含路径叠加')};
$('focus').onclick=()=>setFocus(!document.body.classList.contains('focused'));
$('fullscreen').onclick=async()=>{
  try{if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen()}
  catch{toast('当前浏览器不支持全屏，可使用 F11')}
};
document.addEventListener('fullscreenchange',()=>changeButton('fullscreen',document.fullscreenElement?'退出全屏':'全屏显示',document.fullscreenElement?'shrink':'expand'));
$('settings').onclick=configure;$('simulation').onclick=scenes;
$('keys').onclick=()=>dialog('快捷键',[['输入指令','/'],['暂停或继续任务','Space'],['放大或还原相机','F'],['关闭弹窗或还原画面','Esc']].map(([name,key])=>'<div class="kv">'+name+'<kbd>'+key+'</kbd></div>').join('')+'<p class="muted">仅作用于本地模拟。输入文字时不会触发运动快捷键。</p>');
$('close').onclick=()=>$('dialog').close();
$('dialog').onclick=e=>{
  const b=$('dialog').getBoundingClientRect();
  if(e.target===$('dialog')&&(e.clientX<b.left||e.clientX>b.right||e.clientY<b.top||e.clientY>b.bottom))$('dialog').close()
};
$('examples').onclick=examples;
$('channel').onclick=()=>{$('choices').hidden=!$('choices').hidden;$('channel').setAttribute('aria-expanded',!$('choices').hidden)};
all('[data-mode]').forEach(b=>b.onclick=()=>setChannel(b.dataset.mode));
document.addEventListener('click',e=>{if(!e.target.closest('.choice'))setChannel(mode,false)});
$('chat').onsubmit=e=>{
  e.preventDefault();
  const value=$('message').value.trim();
  if(!value){examples();return}
  if(mode==='vision')ask(value);else command(value);
  $('message').value='';
};
$('miniMap').onclick=$('enlarge').onclick=()=>setPage('navigation');
all('[data-page]').forEach(b=>b.onclick=()=>setPage(b.dataset.page));
all('[data-cmd]').forEach(b=>b.onclick=()=>command(b.dataset.cmd));
$('toggle').onclick=$('mapToggle').onclick=toggleMotion;
$('end').onclick=$('mapEnd').onclick=()=>confirmDialog('结束当前任务？','结束后将取消剩余点位并保留模拟位置。如需稍后继续，请使用暂停。','结束任务',()=>command('结束任务'));
$('emergency').onclick=emergencyStop;
document.addEventListener('keydown',e=>{
  if(e.repeat||e.isComposing||e.altKey||e.ctrlKey||e.metaKey||$('dialog').open)return;
  if(e.key==='Escape'){setFocus(false);setChannel(mode,false);document.activeElement.blur();return}
  if(e.target.matches('input,select,textarea'))return;
  if(e.key==='/'&&!document.body.classList.contains('focused')){e.preventDefault();setPage('overview');$('message').focus()}
  if(e.key.toLowerCase()==='f'&&page==='overview')$('focus').click();
  if(e.code==='Space'&&active()&&!e.target.closest('button,[role=button]')){e.preventDefault();toggleMotion()}
});
drawPrefs();resetDemo();
let last=performance.now();
function tick(){
  const now=performance.now();
  $('clock').textContent=dateTime();
  if(!document.hidden)updateTime(Math.min((now-last)/1000,.5));
  last=now;
}
tick();setInterval(tick,150);
