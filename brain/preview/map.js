// Topological diagram, intentionally not a metric navigation map.
const points=[[0,0],[.23,0],[.425,0],[.62,0],[.81,0],[1,0],[1,.5],[1,1],[.81,1],[.62,1],[.425,1],[.23,1],[.23,.5],[0,.5]];
let zoom=1,panX=0,panY=0,drag=null,geometry={};
function mapSVG(big) {
  const host=$(big?'bigMap':'miniMap');
  const w=host.clientWidth,h=host.clientHeight;
  if(!w||!h)return;
  const r=big?Math.min(25,w*.036,h*.07):Math.min(11,w*.032,h*.103);
  const marginX=Math.max(r+9,w*.076), height=Math.min(h-r*2-(big?70:18),w*.32);
  const xy=points.map(([x,y])=>[marginX+x*(w-2*marginX),(h-height)/2+y*height]);
  geometry[host.id]={xy,r};
  const [px,py]=xy[state.node-1];
  const path=(p,q)=>'M'+p.join(' ')+' L'+q.join(' ');
  const uid=big?'large':'mini';
  let svg='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 '+w+' '+h+'" aria-label="14 点正向巡航示意图">'+
    '<defs><radialGradient id="glow'+uid+'"><stop stop-color="#00ebbe" stop-opacity=".48"/><stop offset="1" stop-color="#07efcd" stop-opacity="0"/></radialGradient></defs>';
  xy.forEach((p,i)=>{
    const q=xy[(i+1)%xy.length];
    const done=state.localized && state.traversed.has(i+1);
    const edgeColor=done?'#39e0bc':'#58677d';
    svg+='<path d="'+path(p,q)+'" fill="none" stroke="'+edgeColor+'" stroke-width="'+(big?3:2)+'" '+(done?'':'stroke-dasharray="5 4"')+'/>';
    if(Math.hypot(q[0]-p[0],q[1]-p[1])>r*2+20 && (big||i===1||i===9)){
      const a=Math.atan2(q[1]-p[1],q[0]-p[0])*180/Math.PI;
      svg+='<path transform="translate('+((p[0]+q[0])/2)+' '+((p[1]+q[1])/2)+') rotate('+a+') scale('+(big?1.35:1)+')" d="M-4 -3.5 1 0 -4 3.5" fill="none" stroke="'+edgeColor+'" stroke-width="2" stroke-linecap="round"/>';
    }
  });
  svg+='<path id="'+uid+'Trail" d="M'+px+' '+py+'" stroke="#43dfc4" stroke-width="'+(big?3:2)+'"/>';
  xy.forEach(([x,y],i)=>{
    const n=i+1,done=state.localized && (n===state.node || state.traversed.has(n));
    const selected=big && Number($('point').value)===n;
    const goal=(state.goal===n || state.followUp===n || (active()&&next(state.node)===n));
    svg+='<g class="'+(big?'node':'')+'" transform="translate('+x+' '+y+')" '+(big?'data-point="'+n+'" tabindex="0" role="button" aria-label="查看 '+n+' 号点"':'')+'>';
    if(selected)svg+='<circle r="'+(r+6)+'" fill="none" stroke="#f4f8ff" stroke-dasharray="3 3" stroke-width="1.5"/>';
    svg+='<circle r="'+r+'" fill="'+(done?'#42dbc1':goal?'#143e39':'#242d39')+'" stroke="'+(done?'#62f4da':goal?'#40ecc9':'#617087')+'" stroke-width="1.4"/>';
    svg+='<text y=".35em" text-anchor="middle" font-family="Segoe UI, Arial, sans-serif" font-size="'+(big?r*.88:r*1.08)+'" font-weight="600" fill="'+(done?'#03261f':goal?'#77ffdd':'#d4ddea')+'">'+n+'</text></g>';
  });
  if(state.localized && !active() && state.offset===0){
    svg+='<circle pointer-events="none" cx="'+px+'" cy="'+py+'" r="'+(r+3)+'" fill="none" stroke="white" stroke-width="2"/>';
  }else if(state.localized){
    svg+='<g pointer-events="none" id="'+uid+'Bot"><circle r="24" fill="url(#glow'+uid+')"/><path d="M12 0 -8 -8 -4 0 -8 8Z" fill="#fff" stroke="#11b598" stroke-width="1.7" stroke-linejoin="round"/></g>';
  }
  host.innerHTML=svg+'</svg>';
  moveMarker(big);
}
function moveMarker(big){
  const uid=big?'large':'mini';
  const geo=geometry[big?'bigMap':'miniMap'];
  if(!geo||!$(uid+'Bot'))return;
  const {xy,r}=geo;
  const [x,y]=xy[state.node-1], [tx,ty]=xy[state.node%count];
  const dx=tx-x,dy=ty-y,len=Math.hypot(dx,dy);
  const t=state.offset/length();
  const part=active()||state.offset>0 ? Math.min(.44,(r+6)/len):0;
  const k=part+(1-2*part)*t;
  const a=x+k*dx,b=y+k*dy;
  const angle=Math.atan2(dy,dx)*180/Math.PI-state.yaw;
  $(uid+'Bot').setAttribute('transform','translate('+a+' '+b+') rotate('+angle+') scale('+(big?1.4:Math.min(1,r/11))+')');
  $(uid+'Trail').setAttribute('d','M'+x+' '+y+'L'+a+' '+b);
}
function details(){
  const kv=(k,v)=>'<div class="kv"><span>'+k+'</span><b>'+v+'</b></div>';
  $('detailStatus').innerHTML=kv('当前任务',taskName())+kv('运动状态',title())+kv('模拟位置',position())+kv('定位状态',state.localized?'已定位':'未定位');
  const n=Number($('point').value);
  $('append').hidden=state.status!=='paused'||!state.goal;
  $('append').disabled=n===state.goal;
  $('undo').hidden=$('append').hidden||!state.followUp;
  $('mapTip').textContent=state.status==='paused' && state.goal
    ? '「追加到站点」保留当前目标和暂停状态。「前往此点」会改换目标并立即模拟出发。'
    : '路线按 1 → 14 → 1 单向绕行。前往单个目标时，可暂停并追加一个后续点位。';
  $('pointInfo').innerHTML=kv('下一相邻点',next(n)+' 号点')+kv('标定朝向（示意）',n===6||n===7?'−90°':n===12||n===14?'90°':n>=8?'180°':'0°');
}
function selectPoint(n){
  $('point').value=n;details();mapSVG(true);
}
function transformMap(level,x,y){
  const area=$('mapArea');
  zoom=Math.max(1,Math.min(3,level));
  const bound=(n,lim)=>Math.max(-lim*(zoom-1)/2,Math.min(lim*(zoom-1)/2,n));
  panX=bound(x,area.clientWidth);panY=bound(y,area.clientHeight);
  $('bigMap').style.transform='translate('+panX+'px,'+panY+'px) scale('+zoom+')';
  $('zoomIn').disabled=zoom===3;$('zoomOut').disabled=zoom===1;
}
$('point').innerHTML=points.map((_,i)=>'<option value="'+(i+1)+'">'+(i+1)+' 号点</option>').join('');
$('point').onchange=e=>selectPoint(e.target.value);
$('bigMap').onkeydown=e=>{
  if(e.key==='Enter'||e.key===' '){e.preventDefault();selectPoint(e.target.closest('[data-point]').dataset.point)}
};
$('bigMap').onpointerdown=e=>{
  drag={x:e.clientX,y:e.clientY,panX,panY,node:e.target.closest('[data-point]')?.dataset.point};
  $('bigMap').setPointerCapture(e.pointerId);
};
$('bigMap').onpointermove=e=>{
  if(!drag)return;
  const x=e.clientX-drag.x,y=e.clientY-drag.y;
  if(Math.hypot(x,y)>6)drag.node=null;
  transformMap(zoom,drag.panX+x,drag.panY+y);
};
$('bigMap').onpointerup=()=>{if(drag?.node)selectPoint(drag.node);drag=null};
$('bigMap').onpointercancel=()=>drag=null;
$('zoomIn').onclick=()=>transformMap(zoom+.5,panX,panY);
$('zoomOut').onclick=()=>transformMap(zoom-.5,panX,panY);
$('fit').onclick=()=>transformMap(1,0,0);
$('verify').onclick=()=>command('核实当前位置');
$('go').onclick=()=>command('去 '+$('point').value+' 号点');
$('append').onclick=()=>command('修改后续，去 '+$('point').value+' 号点');
$('undo').onclick=()=>command('放弃修改');
new ResizeObserver(()=>{mapSVG(false);mapSVG(true);transformMap(zoom,panX,panY)}).observe($('mapArea'));
new ResizeObserver(()=>mapSVG(false)).observe($('miniMap'));
