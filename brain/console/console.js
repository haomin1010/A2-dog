'use strict';
const text=(id,v)=>{const el=$(id);if(el.textContent!==v)el.textContent=v};
const fmt=v=>Number.isFinite(v)?v.toFixed(2):'—';
const clock=()=>new Date().toLocaleTimeString('zh-CN',{hour12:false});
const labels={heard:'听到',meaning:'理解',say:'回复',plan:'规划',step:'执行',result:'结果',vision:'视觉',info:'系统',error:'异常',stop:'停车',collision:'风险',wake:'唤醒',summary:'汇总',tool:'工具'};
const events=[], trace=[], marks=[];
let page='overview',lastState=null,session='',seq=0,player=null,review=false,
    trailKey='',trailActive=false,connTimer,channel='text',layers=true,filter='all',busy=false,
    lastSeen=0,toastId,previousMap='',levelHistory=Array(12).fill(0);
const show=(id,v)=>$(id).hidden=!v;
function toast(message){
  text('toast',message);show('toast',true);clearTimeout(toastId);
  toastId=setTimeout(()=>show('toast',false),3200);
}
function goPage(id){
  if(document.body.classList.contains('focused'))focusMode(false);
  page=id;
  all('nav button').forEach(b=>{
    show(b.dataset.page,b.dataset.page===id);
    if(b.dataset.page===id)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current');
  });
  if(page==='history')drawLogs();
  window.scrollTo(0,0);mapView.draw();
  if(page==='overview')$('feed').scrollTop=$('feed').scrollHeight;
}
function eventRow(e){
  const row=document.createElement('div');
  row.className='row '+(labels[e.kind]?e.kind:'info');
  row.innerHTML='<time></time><span></span><p></p>';
  row.children[0].textContent=e.t;
  row.children[1].textContent=labels[e.kind]||'信息';
  row.children[2].textContent=e.text;
  if(Number.isFinite(e.sec)){
    row.classList.add('seekable');row.tabIndex=0;row.role='button';row.title='回放至此刻';
    row.onclick=()=>{if(page!=='overview')goPage('overview');player.seek(e.sec)};
    row.onkeydown=ev=>{if(ev.key==='Enter')row.click()};
  }
  return row;
}
function clearTrail(){
  trace.length=marks.length=0;
  trailKey='';trailActive=false;
}
function syncTrail(s){
  const t=s.trail;
  if(!t||!mapView.grid)return;
  if(t.key!==trailKey){
    if(!Array.isArray(t.points)||!Array.isArray(t.risks)){clearTrail();return}
    trace.splice(0,trace.length,...t.points);
    marks.splice(0,marks.length,...t.risks);
    trailKey=t.key;
  }
  trailActive=t.active;
}
function append(e){
  events.push(e);
  if(events.length>600)events.shift();
  const feed=$('feed'),follow=feed.scrollHeight-feed.scrollTop-feed.clientHeight<27;
  feed.append(eventRow(e));if(feed.childElementCount>140)feed.firstChild.remove();
  if(follow)feed.scrollTop=feed.scrollHeight;
  if(e.kind==='error'||e.kind==='stop')toast(e.text);
}
function matches(){
  const query=$('query').value.trim().toLowerCase();
  return events.filter(e=>(filter==='all'||e.kind===filter)&&
    (e.t+' '+(labels[e.kind]||'')+' '+e.text).toLowerCase().includes(query)).reverse();
}
function drawLogs(){
  const rows=matches(),h=$('events'),old=h.scrollHeight,offset=h.scrollTop;
  h.replaceChildren(...rows.map(eventRow));
  if(!rows.length)h.innerHTML='<p class="empty">暂无匹配记录</p>';
  if(offset>20)h.scrollTop=offset+h.scrollHeight-old;
  text('count',(review?'实测回放 · 点击记录定位时间':'本次会话')+' · '+rows.length+' 条');
  $('export').disabled=!rows.length;
  all('#types button').forEach(b=>b.setAttribute('aria-pressed',b.dataset.kind===filter));
}
function download(blob,file){
  const a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download=file;a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),8000);
}
function modal(title,html){
  text('dialogTitle',title);$('body').innerHTML=html;$('dialog').showModal();
}
function confirmAction(title,description,label,fn){
  modal(title,'<p id="explain"></p><button id="ok" class="primary"></button><button id="back" class="wide">返回</button>');
  text('explain',description);text('ok',label);
  $('ok').onclick=()=>{$('dialog').close();fn()};
  $('back').onclick=()=>$('dialog').close();
}
function kv(id,pairs){
  const rows=pairs.map(([k,v])=>{
    const el=document.createElement('div');el.className='kv';
    el.innerHTML='<span></span><b></b>';el.firstChild.textContent=k;el.lastChild.textContent=v;return el;
  });
  $(id).replaceChildren(...rows);
}
function changeButton(id,label,glyph){
  $(id).title=label;$(id).setAttribute('aria-label',label);$(id).innerHTML=icon(glyph);
}
function focusMode(on){
  document.body.classList.toggle('focused',on);
  changeButton('focus',on?'还原画面':'放大画面',on?'minimize':'maximize');
}
function settings(){
  const options={...mapView.options,quiet:document.body.classList.contains('quiet')};
  const names={layer:'PCD 俯视底图',paths:'规划路径',risks:'423 风险位置',quiet:'减少界面动效'};
  modal('显示设置',Object.keys(names).map(k=>'<button class="setting" data-key="'+k+'" aria-pressed="'+options[k]+'">'+names[k]+'<span class="switch"></span></button>').join('')+
      '<p class="muted">俯视图只显示选取高度内的点云投影。规划路径仅在有对应数据时出现，风险位置取自相邻定位帧。</p>');
  all('[data-key]').forEach(b=>{
    const k=b.dataset.key;
    if(k==='layer'&&!mapView.grid?.points?.length){b.disabled=true;b.title='没有已核验的点云底图'}
    b.onclick=()=>{
      options[k]=!options[k];b.setAttribute('aria-pressed',options[k]);
      document.body.classList.toggle('quiet',options.quiet);mapView.setOptions(options);
      if(review)$('layers').setAttribute('aria-pressed',options.layer);
    };
  });
}
function status(){
  const g=mapView.grid,s=lastState||{};
  modal('连接与地图','<div id="checks"></div><p class="muted" id="notes"></p>');
  kv('checks',[
    ['来源',review?$('camSource').title:$('simulation').textContent],
    ['机载心跳',review?'回放不连接设备':s.online?fmt(s.heartbeat)+' 秒前':'未收到有效心跳'],
    ['当前查看',g?.map||'—'],
    ['机载定位',review?'历史记录':s.body?.nav?.localized?s.body.nav.localization_map||'—':'未确认'],
    ['拓扑',g?g.topology+' · v'+g.version:'未同步'],
    ['俯视底图',g?.points?.length?g.points.length+' 个采样点':'未提供匹配数据'],
    ['地图版本标识',g?.id?.slice(0,12)||'—'],
    ['相机',review?'本次无同步录像':s.video?'上一帧 '+fmt(s.video.frame_age)+' s':'未开启']
  ]);
  text('notes',review?'本页只读。回放采用历史定位与规划数据，地图位置随时间变化，不向机器狗下发指令。':'底图与机载点云校验一致才会叠加。姿态、位置和动作结果以机载回执为准。');
}
function examples(){
  const q=channel==='vision'?['前面有什么？','视野内有几个人？','左侧有哪些设备？']:
    ['任务进度','检查一下我在哪','上次任务结果','去四号点和八号点分别统计人数','开始巡航'];
  modal('填入示例','<p class="muted">选择只填入内容，发送前请核对设备和任务。</p>'+q.map(t=>'<button class="example">'+t+icon('arrow')+'</button>').join(''));
  all('.example').forEach(b=>b.onclick=()=>{$('dialog').close();$('message').value=b.textContent;$('message').focus()});
}
async function request(url,options={},timeout=2500){
  const controller=new AbortController(),handle=setTimeout(()=>controller.abort(),timeout);
  try{
    const res=await fetch(url,{...options,signal:controller.signal,cache:'no-store'});
    const isJson=res.headers.get('content-type')?.includes('application/json');
    const obj=isJson?await res.json():null;
    if(!res.ok)throw Error(obj?.msg||(!isJson&&await res.text())||'服务暂不可用');
    if(!obj||obj.ok===false)throw Error(obj?.msg||'返回格式错误');
    return obj;
  }finally{clearTimeout(handle)}
}
function snapshotKey(){
  const nav=lastState?.body?.nav||{};
  return [session,mapView.grid?.id,nav.control,nav.destination,nav.localized,lastState?.online,
          lastState?.body?.posture,lastState?.body?.busy,lastState?.task?.index,lastState?.task?.pending].join('|');
}
async function post(message,vision=false){
  const priority=!vision&&['/stop','/damp'].includes(message);
  if(review||(!priority&&busy))return;
  if(!vision&&(!lastState?.can_command||(!priority&&(!lastState.online||Date.now()-lastSeen>1500)))){
    toast('机载连接不可用，未提交指令');return;
  }
  if(!priority)busy=true;
  try{
    const result=await request(vision?'/api/look':'/api/cmd',{
      method:'POST',headers:{'Content-Type':'application/json','X-A2-Session':session},
      body:JSON.stringify(vision?{q:message}:{text:message,layout_id:mapView.grid?.id||null})
    },vision?35000:3000);
    if(vision)toast(result.answer||'视觉结果请查看记录');
    else toast('已提交，等待执行反馈');
    if($('message').value.trim()===message)$('message').value='';
  }catch(e){toast(e.name==='AbortError'?'请求超时，执行结果未知，请核对现场状态':e.message)}
  finally{if(!priority)busy=false}
}
function confirmCommand(cmd,why){
  if(review)return;
  const key=snapshotKey();
  confirmAction('核对操作',why+'　「'+cmd+'」','确认发送',()=>{
    if(key!==snapshotKey())return toast('设备、目标或任务状态已变化，请重新核对');
    post(cmd);
  });
  $('explain').dataset.command='true';
}
function dispatch(cmd){
  if(!cmd)return;
  if(cmd==='/stop'||cmd==='/damp'||/^(任务进度|检查一下我在哪|上次任务结果|上次失败原因)$/.test(cmd))return post(cmd);
  confirmCommand(cmd,'此请求将提交到当前控制服务，请确认现场和目标。');
}
function channelMode(m){
  channel=m;show('choices',false);$('channel').setAttribute('aria-expanded','false');
  text('channelName',m==='vision'?'视觉问答':'文字指令');
  $('message').placeholder=m==='vision'?'询问当前相机画面':'输入指令，例如「任务进度」';
}
function video(s){
  const v=s.video, img=$('cameraImage');
  const fresh=v&&Number.isFinite(v.frame_age)&&v.frame_age<1;
  if(v&&!img.hasAttribute('src'))img.src='/stream';
  if(!v&&img.hasAttribute('src'))img.removeAttribute('src');
  const available=fresh&&img.naturalWidth>0;
  show('cameraImage',available);show('noVideo',!available);
  text('noVideo',v?'等待新鲜视频帧':s.standby?'主机就绪，尚未接入机载服务':'未接入前置相机');
  text('fps',fresh?'源 '+v.fps+' FPS  ·  '+Math.round(v.frame_age*1000)+' ms':'无画面');
  document.querySelector('.source').classList.toggle('off',!available);
  $('capture').disabled=!available;
  const boxes=(s.boxes||[]).map((b,i)=>(i+1)+'. '+b.label);
  text('detections',boxes.join('　'));show('detections',available&&boxes.length);
  return available;
}
function paintMap(f){
  mapView.update(f);
  const {pose,destination}=f,grid=mapView.grid;
  text('topo',grid?.topology||lastState?.body?.nav?.topology||'未同步');
  document.querySelector('.mapname').textContent=grid?grid.map+' / '+grid.topology+' · v'+grid.version:'地图未同步';
  const n=mapView.nodes.get($('point').value);
  const p=pose&&grid?pose:null;
  const dist=node=>Math.hypot(node.x-p.x,node.y-p.y);
  const digits=node=>fmt(node.x)+', '+fmt(node.y)+' m';
  const hits=p?[...mapView.nodes.values()].filter(v=>dist(v)<=v.radius):[];
  const at=hits.length===1?hits[0].name+' 附近':hits.length>1?'多个点位重叠':'点位之间';
  const task=lastState?.task;
  const pairs=[['状态',f.phase],['当前目标',destination||'—'],['地图坐标',p?digits(p):'—'],
            ['朝向',p?mapView.angle(p.yaw):'—'],['所在区域',p?at:'—']];
  if(task?.steps?.length)pairs.push(['任务步骤',task.index+' / '+task.steps.length],['执行计划',task.steps.join(' → ')]);
  if(!review&&f.trace?.length){
    const coord=([x,y])=>fmt(x)+', '+fmt(y)+' m';
    pairs.push(['实测起点',coord(f.trace[0])],[f.trailActive?'最新采样':'实测终点',coord(f.trace.at(-1))]);
  }
  if(review)pairs.push(['回放时刻',f.stamp],['423 提示',f.alerts.length+' 条']);
  kv('detailStatus',pairs);
  kv('pointInfo',n?[['坐标',digits(n)],['标定朝向',mapView.angle(n.yaw)],
    ['直线距离',p?fmt(dist(n))+' m':'—'],['朝向差',p?mapView.angle(p.yaw-n.yaw):'—']]:[]);
  const reported=lastState?.body?.nav?.localization_map;
  text('mapTip',review?'历史数据只读。点选节点可查看当时距离和朝向差。':!grid?'机载端未提供匹配的地图版本，暂不显示位置。':reported&&reported!==grid.map?'机载上报的定位图为 '+reported+'，与当前拓扑不符，已隐藏位置。':!pose?(f.trace?.length?'定位未确认，仅显示已记录轨迹。终点为最后实测位置。':'定位未确认，已隐藏位置。'):task?.editable?'修改后续会替换当前目标以后的步骤，保持暂停。':'选中点位只查看详情。方位和直线距离不代表避障路径。');
  const bearing=p&&mapView.nodes.get(destination);
  show('bearing',!!(bearing&&layers&&!review&&f.video));
  if(bearing){
    const delta=mapView.wrap(Math.atan2(bearing.y-p.y,bearing.x-p.x)-p.yaw);
    const distance=dist(bearing),deg=delta*180/Math.PI,angle=Math.round(Math.abs(deg));
    const direction=distance<.1?'近目标':angle<=5?'正前方':angle>=175?'正后方':(deg>0?'左 ':'右 ')+angle+'°';
    $('pointer').setAttribute('transform','rotate('+(-deg)+' 22 22)');
    $('pointer').setAttribute('visibility',distance<.1?'hidden':'visible');
    text('bearingLabel',destination+' · '+direction);
    text('bearingRange','直线 '+fmt(distance)+' m');
  }
}
function metrics(f){
  const v=(f.battery||[]).map(n=>Number.isFinite(n)?Math.round(n)+'%':'—');
  text('cells',v.length?v.join(' / '):'—');
  text('mode',f.phase);
  text('location',f.pose?'已定位':f.online?'未定位':'—');
  if(review){
    text('speedTitle','机身朝向');text('speed',mapView.angle(f.pose.yaw));
    text('missionName',f.destination?'前往 '+f.destination:'巡航记录结束');
    text('progress',f.step+' / '+f.total+' 段');
    document.body.dataset.state=f.phase==='回放中'?'running':'paused';
  }else{
    text('speed',Number.isFinite(f.speed)?fmt(f.speed)+' m/s':'—');
    const s=lastState,nav=s.body?.nav||{};
    text('missionName',(s.online&&(s.current||f.destination&&'前往 '+f.destination||s.body.busy))||f.phase);
    text('progress',s.task?.steps?.length?s.task.index+' / '+s.task.steps.length:nav.busy?'导航中':'');
    document.body.dataset.state=!s.online?'idle':nav.control;
  }
  paintMap(f);
}
function voiceStatus(s){
  const v=s.voice||{},guard=v.guard||(s.speaking?'speaking':null);
  const stage=!s.listening?'off':v.stage==='error'?'error':guard||v.stage||'listening';
  const labels={off:'未监听',starting:'启动中',waiting:'等待音频',error:'收音异常',
    capturing:'正在收音',transcribing:'正在识别',speaking:'播报中',tail:'回声保护',
    listening:v.local?(v.awake?'可追问 '+v.query_seconds+' 秒':'本地监听'):(v.awake?'等待指令':'监听中')};
  const ready=s.listening&&!['off','error','starting','waiting'].includes(stage);
  const hint=!ready?'':v.quick?(s.mic_test?'模拟短停':'可直接喊停'):guard?'请稍候':v.local&&v.awake?'动作需唤醒':v.awake?'已唤醒':'';
  $('listening').dataset.stage=stage;
  $('listening').title=guard?'按语音播放和回声保护的预计时长显示':v.local?
    '本机转写。请将阿波罗和需求连在一起说。仅显示可追问时允许省略名字查询。':'麦克风输入与语音识别状态';
  text('listenText',labels[stage]||'未监听');
  show('listenHint',!!hint);text('listenHint',hint);
  document.querySelector('.wake').textContent=s.wake_words?.length?'唤醒词「'+s.wake_words.join('、')+'」':'';
  levelHistory.push(s.level||0);levelHistory.shift();
  [...$('meter').children].forEach((el,i)=>el.style.height=3+19*levelHistory[i]+'px');
}
function taskStatus(s,nav,phase){
  const t=s.task,steps=t?.steps||[],i=t?.index;
  const active=s.online&&(t||nav.busy||s.body.busy);
  show('taskHud',!!active);
  if(!active)return;
  const patrol=['patrol','reverse_patrol'].includes(t?.tool);
  const label=nav.destination?(patrol?'巡航至 ':'前往 ')+nav.destination:
    steps[i-1]||s.current||s.body.busy||'正在准备';
  $('taskHud').dataset.control=nav.control||'idle';
  text('taskPhase',t?.pending||['paused','cancelled','replacing'].includes(nav.control)?phase:'执行中');
  text('taskLabel',label);
  text('taskCount',steps.length>1&&i?i+' / '+steps.length:'');
}
function recognitionStatus(s){
  const test=!!s.mic_test, r=s.recognition||{};
  document.body.classList.toggle('mic-test',test);
  for(const id of ['manual','chat','emergency'])show(id,!test);
  show('recognition',test);show('testHint',test);
  text('unwoken',test&&s.preview_text?'未受理 · 仅本地预览  '+s.preview_text:'');
  text('rawText',r.heard||'等待你说话…');
  text('intentText',r.pending?'正在理解…':r.meaning||'—');
  const cost=r.elapsed===0?'<1':r.elapsed;
  text('intentSource',r.pending?'大模型判断中':r.source?r.source+' · '+cost+' ms':'等待唤醒');
  $('intentSource').title='从转写结束到判断完成的时间，不含录音、识别和执行';
  if(test){
    text('testNote',s.voice?.awake?'可追问本地只读问题':'每句连说「阿波罗」和需求。'+
      (s.semantic?'本地未匹配时，仅将唤醒后的这句文字交给大模型。':'当前只用本地规则。'));
  }
}
function renderLive(s){
  recognitionStatus(s);
  const nav=s.body?.nav||{},signals=s.signals||{}, pose=s.online&&nav.localized?nav.pose:null;
  const label=s.mic_test?'语音测试 · 只听':s.standby?'主机待机 · 只读':!s.online?(s.can_command?'机载离线':'画面模式'):s.mock?'模拟机':s.mock===false?'机载在线':'旧版连接';
  text('simulation',label);
  $('simulation').classList.toggle('connected',!!(s.online&&s.mock===false));
  const phase=s.mic_test?'控制已禁用':!s.online?'未连接':s.task?.pending?'控制确认中':({
    paused:'已暂停',cancelled:'已取消续走',running:'导航中',replacing:'换点中'
  })[nav.control]||(s.body.busy?'执行中':({standing:'站立',lying:'趴下'})[s.body.posture]||'待机');
  text('clock',clock());
  const hasVideo=video(s);
  voiceStatus(s);
  taskStatus(s,nav,phase);
  const online=s.online&&s.can_command, paused=nav.control==='paused', holding=nav.control==='cancelled';
  const active=!!(s.body?.busy||s.task||nav.busy);
  $('emergency').disabled=!s.can_command;
  all('[data-cmd]').forEach(b=>b.disabled=!online||active||holding);
  for(const id of ['toggle','mapToggle']){
    const cmd=paused?'继续任务':active?'/stop':'开始巡航';
    const name=paused?'继续任务':active?(nav.control==='running'?'暂停任务':'停止动作'):'开始巡航';
    if($(id).dataset.command!==cmd||$(id).textContent!==name){
      $(id).innerHTML=icon(active&&!paused?'pause':'play')+name;$(id).dataset.command=cmd;
    }
    $(id).disabled=!online||holding||(paused&&!pose)||(!active&&(!mapView.grid||!pose||s.body.posture!=='standing'));
  }
  for(const id of ['end','mapEnd'])$(id).disabled=!online||holding||(!(nav.control&&nav.busy)&&!s.task?.route);
  const mayReplace=paused&&nav.replace&&s.task?.tool==='go_to';
  $('go').disabled=!online||!pose||!mapView.grid||holding||s.body.posture!=='standing'||(active&&!mayReplace)
    ||s.task?.pending||paused&&$('point').value===nav.destination;
  $('verify').disabled=!online||active||nav.control!=='idle'||nav.topology!=='lab_empty0'||nav.configured_map!=='lab_empty'||s.body.posture!=='standing';
  show('append',s.task?.editable&&mapView.grid);show('undo',s.task?.editable&&s.task?.undo);
  $('undo').disabled=!online;
  $('append').disabled=!pose||$('point').value===nav.destination;
  $('message').disabled=channel==='vision'?!(s.can_look&&hasVideo):!online;
  document.querySelector('.send').disabled=$('message').disabled;
  const legend=document.querySelector('#navigation .legend span');
  legend.textContent=trace.length&&!trailActive?'上次轨迹':'本次轨迹';
  metrics({pose,trace,trailActive,video:hasVideo,destination:nav.destination,plan:signals.plan,alerts:marks,
           battery:signals.battery,speed:signals.speed,phase,online:s.online,
           notice:s.online?'等待机载拓扑版本':'机载连接不可用'});
}
