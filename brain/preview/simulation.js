// All motion, positions and feedback below belong to the browser demonstration only.
// Simplified one-way loop for lab_empty0. No point cloud or recorded poses are loaded.
const legs = [2,1.5,1.5,1.5,1.5,1.5,.6,1.5,1.5,1.5,1.5,1.1,2,1];
const count = legs.length;
const next = n => n % count + 1;
const length = () => legs[state.node-1];
const active = () => ['running','paused'].includes(state.status);
const state = {};
const labels = {heard:'指令',say:'回复',step:'执行',vision:'视觉',info:'系统',error:'提示'};
const prefs = {overlay:true,listen:true,rate:.5,quiet:matchMedia('(prefers-reduced-motion: reduce)').matches};
let page='overview', logs=[], logFilter='all', mode='text', toastTimer;
const pad = n => String(n).padStart(2,'0');
function dateTime(date=new Date()){
  return date.getFullYear()+'-'+pad(date.getMonth()+1)+'-'+pad(date.getDate())+'  '+[date.getHours(),date.getMinutes(),date.getSeconds()].map(pad).join(':');
}
function toast(text){
  $('toast').textContent=text;
  $('toast').hidden=false;
  clearTimeout(toastTimer);
  toastTimer=setTimeout(()=>$('toast').hidden=true,2800);
}
function row(event) {
  const el=document.createElement('div');
  el.className='row '+event.kind;
  el.innerHTML='<time></time><span></span><p></p>';
  el.children[0].textContent=event.at.slice(-8);
  el.children[1].textContent=event.label;
  el.children[2].textContent=event.text;
  return el;
}
function record(kind,text,{seconds=0,label=labels[kind],show=true,passive=false}={}){
  const event={kind,label,text,at:dateTime(new Date(Date.now()+seconds*1000))};
  logs.unshift(event);
  if(logs.length>400)logs.pop();
  if(show){
    const feed=$('feed');
    const follow=feed.scrollHeight-feed.scrollTop-feed.clientHeight<25;
    if(passive && feed.lastChild?.classList.contains('waypoint')) feed.lastChild.remove();
    const entry=row(event);
    entry.classList.toggle('waypoint',passive);
    feed.append(entry);
    if(feed.children.length>120) feed.firstChild.remove();
    if(follow || !passive) feed.scrollTop=feed.scrollHeight;
  }
  if(page==='history') renderLogs();
}
function respond(text,kind='say',notify=false){
  record(kind,text);
  if(notify || kind==='error' || page!=='overview' || document.body.classList.contains('focused'))toast(text);
}
function resetDemo(cold=false){
  Object.assign(state,{status:cold?'idle':'running',node:cold?1:3,offset:cold?0:.3,goal:null,localized:!cold,pose:'站立',yaw:0,
    traversed:new Set(cold?[]:[1,2]),followUp:null});
  logs=[]; $('feed').replaceChildren(); $('query').value=''; logFilter='all';
  record('info',cold?'冷启动示例已载入，尚未初始化定位。':'本地巡航模拟已载入。',{seconds:-24,show:false});
  if(cold){
    record('heard','阿波罗，去 3 号点。',{seconds:-4,label:'语音'});
    record('error','无法出发，尚未初始化定位。',{seconds:-3});
    record('say','请告诉我所在点位，例如「你在一号点，请开启定位」。',{seconds:-2});
  }else{
    record('info','定位核实通过，使用 lab_empty0 正向闭环。',{seconds:-22,show:false});
    record('heard','阿波罗，开始实验室巡航。',{seconds:-21,label:'语音'});
    record('say','收到，开始巡航，沿 14 个点位绕行一圈。',{seconds:-20});
    record('step','已通过 2 号点。',{seconds:-10,show:false});
    record('step','已通过 3 号点，正在前往 4 号点。',{seconds:-1,passive:true});
  }
  $('point').value='8'; draw();
}
function title(){
  if(state.status==='stopped')return '阻尼急停';
  if(state.status==='idle')return state.pose==='趴下'?'已趴下':'待机中';
  if(state.status==='paused')return '已暂停';
  return state.goal?'导航中':'巡航中';
}
function position(){
  if(!state.localized)return '尚未定位';
  if(state.offset<.001)return state.node+' 号点';
  return state.node+' → '+next(state.node)+' 号点之间';
}
function statusText(){
  if(state.status==='stopped')return '模拟已锁定';
  if(!state.localized)return '等待定位';
  if(!active())return position();
  return (state.status==='paused'?'暂停前往 ':'正在前往 ')+next(state.node)+' 号点';
}
function taskName(){
  if(!active())return '无进行中任务';
  if(!state.goal)return '环线巡航';
  return state.followUp ? state.goal+' → '+state.followUp+' 号点' : '目标 '+state.goal+' 号点';
}
function describe(){
  if(!state.localized)return '当前未定位，无法自动判断点位。请说明阿波罗所在的点号。';
  if(state.yaw)return '位于 '+position()+'，朝向偏差 '+Math.abs(state.yaw)+'°，请核实朝向。';
  return '定位有效，当前位于 '+position()+'。';
}
function updateTime(dt){
  if(state.status!=='running')return;
  state.offset+=dt*.30*prefs.rate;
  if(state.offset>=length()){
    state.offset-=length();
    state.traversed.add(state.node);
    state.node=next(state.node);
    if(state.node===state.goal && state.followUp){
      state.goal=state.followUp;state.followUp=null;
      respond('已到达 '+state.node+' 号点，按新计划继续前往 '+state.goal+' 号点。','step',true);
    }else if(state.node===(state.goal||1)){
      const msg=state.goal?'已到达 '+state.goal+' 号点，保持原地。':'巡航完成，已回到 1 号点。';
      Object.assign(state,{status:'idle',offset:0,goal:null});
      respond(msg,'step',true);
    }else{
      record('step','已通过 '+state.node+' 号点，正在前往 '+next(state.node)+' 号点。',{passive:true});
    }
    draw();
  }else updateMotion();
}
function toggleMotion(){
  if(state.status==='stopped'){resetDialog();return}
  if(!active()){
    if(!state.localized){
      setPage('overview');setChannel('text');$('message').value='阿波罗，你在一号点，请开启定位';
      $('message').scrollIntoView({block:'nearest'});return;
    }
    command('开始巡航');return;
  }
  command(state.status==='running'?'暂停任务':'继续任务');
}
function emergencyStop(){
  $('dialog').close();
  setFocus(false);setPage('overview');
  Object.assign(state,{status:'stopped',goal:null,followUp:null,pose:'阻尼',localized:false});
  record('error','已模拟阻尼急停，任务终止。重置模拟后可重新操作。');
  draw();toast('模拟急停已生效 · 未向真机发送指令');
}
function begin(goal=null){
  if(!state.localized)return respond('无法出发，尚未初始化定位。请明确所在点号。','error');
  if(state.pose!=='站立')return respond('当前处于趴下状态，请先站起。','error');
  if(state.yaw)return respond('朝向与标定不符，请先恢复朝向。','error');
  if(goal && state.node===goal && !state.offset)return respond('已在 '+goal+' 号点，无需移动。','say',true);
  if(!active())state.traversed.clear();
  state.goal=goal;state.followUp=null;state.status='running';
  respond(goal?'目标已切换为 '+goal+' 号点，沿正向路线前往。':'开始正向巡航，返回 1 号点结束。','step');
}
function manual(action) {
  if(active())return confirmDialog('结束导航并执行动作？','「'+action+'」会结束当前模拟任务，后续路线将被取消。','结束并执行',()=>{
    if(state.status==='stopped')return;
    state.status='idle';state.goal=null;state.followUp=null;manual(action);draw();
  });
  if(/站|趴/.test(action)){
    state.pose=action.includes('站')?'站立':'趴下';
    respond('已'+state.pose+'，保持原地。','step');
  }else if(state.pose!=='站立')respond('请先站起，再进行转向。','error');
  else{
    state.yaw+=action.includes('左')?30:-30;
    state.yaw=((state.yaw+540)%360)-180;
    respond('已'+action+'，相对标定朝向 '+state.yaw+'°。','step');
  }
}
function pointNumber(t){
  const m=t.match(/(\d+|十[一二三四五六七八九]?|[一二两三四五六七八九])(?:号点?|点)/);
  if(!m)return null;
  const digit=c=>'一二三四五六七八九'.indexOf(c)+1;
  return Number.isFinite(+m[1])?+m[1]:m[1][0]==='十'?10+digit(m[1][1]):digit(m[1].replace('两','二'));
}
function command(text){
  const t=text.replace(/[，。！？、,.?!\s]/g,'').replace(/^阿波罗/,'');
  if(!t)return respond('请输入要模拟的指令。','error');
  if(state.status==='stopped')return respond('已模拟急停，请先重置模拟。','error');
  record('heard',text);
  const goal=pointNumber(t);
  if(/^(阻尼急停|急停|\/damp)$/.test(t)){emergencyStop();return}
  if(/逆向|反向/.test(t))respond('lab_empty0 缺少反向连边，无法逆向巡航。当前任务保持不变。','error');
  else if(/(停止巡航|结束任务|取消任务|结束巡航)$/.test(t)){
    if(active()){
      state.status='idle';state.goal=null;state.followUp=null;
      respond('任务已结束，模拟位置保留。','step');
    }else respond('当前没有进行中的任务。');
  }else if(/^(暂停任务?|暂停|停下[来]?|停止|停|别动|站住|\/stop)$/.test(t)){
    if(state.status==='running'){state.status='paused';respond('已暂停，定位保留。下一点为 '+next(state.node)+' 号点。','step')}
    else respond(active()?'已暂停。':'没有需要暂停的任务。');
  }else if(/^(继续|恢复)(任务|巡航|导航)?$/.test(t)){
    if(state.status==='paused'){state.status='running';respond('已恢复任务，继续前往 '+next(state.node)+' 号点。','step')}
    else respond('当前没有可恢复的任务。');
  }else if(goal!==null && (goal<1||goal>count))respond('模拟地图只有 1 至 14 号点。','error');
  else if(/^(修改后续|放弃修改)/.test(t)){
    if(state.status!=='paused'||!state.goal)respond('请先指定单个目标点并暂停，再修改后续任务。','error');
    else if(/放弃修改|到站结束/.test(t)){
      state.followUp=null;respond('已取消追加点位，将在 '+state.goal+' 号点结束。任务仍暂停。');
    }else if(goal===state.goal)respond('追加点位与当前目标相同，未修改任务。','error');
    else if(!goal || !/^修改后续(任务)?(再)?去(\d+|[一二两三四五六七八九十]+)号?点?$/.test(t))respond('请填写一个后续点位，例如「修改后续，去六号点」。','error');
    else{
      state.followUp=goal;
      respond('先去 '+state.goal+' 号点，再去 '+goal+' 号点。任务仍暂停，点击继续后出发。');
    }
  }
  else if(/定位/.test(t)&&/去|前往/.test(t))respond('请将定位和移动分开下达，未执行移动。','error');
  else if(/定位|位置|在哪|^你在|^\/state/.test(t)){
    if(!state.localized && /你在/.test(t) && goal){
      Object.assign(state,{localized:true,node:goal,offset:0,yaw:0});
      respond('模拟已在 '+goal+' 号点定位，保持原地。');
    }else if(state.localized && goal && (state.node!==goal || state.offset>0)){
      respond('已有位置为 '+position()+'，与口述点位不一致。保留原定位。','error');
    }else respond(describe());
  }else if(/^((请)?(开始|执行|启动)?)?(实验室|环线|正向)?巡[航回]$/.test(t))begin();
  else if(goal && /^(请)?(去|前往|改去|导航到|到)/.test(t)&& !/再|然后|等|[和及]|不要/.test(t))begin(goal);
  else if(/^(站起来?|趴下|向?[左右]转(30|三十)度?)$/.test(t))manual(t);
  else if(/任务进度|当前任务/.test(t))respond(taskName()+'，'+statusText()+'。');
  else respond('这个示例暂不支持该说法。点击输入框旁的闪电查看可用指令。','error');
  draw();
}
function ask(text){
  record('vision',text,{label:'提问'});
  let answer='示意图中，左边是机械臂和工作台，右边有绿植和两个橙色锥桶。';
  if(/人/.test(text))answer='示意图中没有看到人员。';
  else if(/锥桶|路锥/.test(text))answer='通道右侧有两个橙色锥桶。';
  else if(/左|机械臂/.test(text))answer='左侧工作台上有一台白色机械臂。';
  else if(!/前面|画面|周围|什么|环境/.test(text))answer='离线示例仅支持询问画面中的设施、人数和锥桶。';
  respond(answer,'vision');
}
