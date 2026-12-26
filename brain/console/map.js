'use strict';
// All geometry is expressed in metres in the localization frame, yaw in radians.
const mapView = (() => {
  const mint='#46ead0', orange='#ffbc64', red='#ff7779';
  let grid=null, nodes=new Map(), layer=true, paths=true, risks=true;
  let zoom=1, dx=0, dy=0, drag=null, projection=null, frame=null;
  const wrap=a=>Math.atan2(Math.sin(a),Math.cos(a));
  const angle=a=>Math.round(wrap(a)*180/Math.PI)+'°';
  const caches=new WeakMap();
  function load(meta){
    if(meta===grid)return;
    grid=meta; zoom=1;dx=dy=0;projection=null;frame=null;
    $('scale').textContent='';
    nodes=new Map((meta?.nodes||[]).map(n=>[n.name,n]));
    $('point').replaceChildren(...[...nodes.keys()].map(n=>new Option(n,n)));
    $('point').disabled=!nodes.size;
    if(grid){
      const points=[...nodes.values()].map(n=>[n.x,n.y]);
      const bounds=pts=>pts.reduce(([l,r,b,t],[x,y])=>[Math.min(l,x),Math.max(r,x),Math.min(b,y),Math.max(t,y)],[Infinity,-Infinity,Infinity,-Infinity]);
      grid.extent=bounds(points);
      grid.scene=bounds(points.concat(grid.points||[]));
    }
    draw();
  }
  function project(canvas,width,height,big,mini){
    const withCloud=!mini && layer && grid.points?.length;
    const [left,right,bottom,top]=withCloud?grid.scene:grid.extent;
    const noRoom=width<500;
    const inset=mini?19:noRoom?22:40;
    const vpad=mini?18:big?32:noRoom?38:56;
    const flat=Math.max(.01,Math.min((width-2*inset)/Math.max(right-left,.5),(height-2*vpad)/Math.max(top-bottom,.5)));
    const scale=flat*(big?zoom:1);
    const cx=width/2+(big?dx:0)-(left+right)*scale/2;
    const cy=height/2+(big?dy:0)+(top+bottom)*scale/2;
    const point=(x,y)=>[cx+x*scale,cy-y*scale];
    if(big){
      projection={point,scale};
      $('scale').textContent=(withCloud?'PCD 俯视 · ':'拓扑 · ')+zoom.toFixed(1)+' ×';
    }
    return {point,scale,withCloud};
  }
  function paint(canvas){
    if(!canvas.clientWidth||!canvas.clientHeight)return;
    const big=canvas.id==='bigMap',mini=canvas.id==='miniCanvas';
    const width=canvas.clientWidth,height=canvas.clientHeight,dpr=Math.min(2,window.devicePixelRatio||1);
    const w=Math.round(width*dpr),h=Math.round(height*dpr);
    if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h}
    const ctx=canvas.getContext('2d');
    ctx.setTransform(dpr,0,0,dpr,0,0);ctx.clearRect(0,0,width,height);
    ctx.textAlign='center';ctx.textBaseline='middle';
    if(!nodes.size||!frame){
      ctx.font='14px Microsoft YaHei, sans-serif';ctx.fillStyle='#a5b2c1';
      ctx.fillText(frame?.notice||'等待地图数据',width/2,height/2);return;
    }
    const {point,scale,withCloud}=project(canvas,width,height,big,mini);
    const drawLine=(p,coords,color,weight,dash=[])=>{
      if(!coords||coords.length<2)return;
      p.strokeStyle=color;p.lineWidth=weight;p.lineJoin='round';p.setLineDash(dash);p.beginPath();
      let pen=false;
      for(const xy of coords){
        if(!xy){pen=false;continue}
        p[pen?'lineTo':'moveTo'](...point(...xy));pen=true;
      }
      p.stroke();p.setLineDash([]);
    };
    const cache=caches.get(canvas),key=[w,h,dpr,big?zoom:1,big?dx:0,big?dy:0,withCloud].join('/');
    if(!cache || cache.key!==key || cache.grid!==grid){
      const base=document.createElement('canvas');base.width=w;base.height=h;
      const p=base.getContext('2d');p.scale(dpr,dpr);
      if(!mini){
        const step=scale<16 ? 5 : scale>150 ? 0.5 : 1;
        const period=step*scale;
        const [ox,oy]=point(0,0);
        p.fillStyle='#91bfea10';
        if(period>6){
          for(let x=ox%period;x<width;x+=period)p.fillRect(x,0,1,height);
          for(let y=oy%period;y<height;y+=period)p.fillRect(0,y,width,1);
        }
        if(withCloud){
          const size=Math.max(1.2,Math.min(3.6,.038*scale));
          p.fillStyle='#87a8c487';
          for(const v of grid.points){const [x,y]=point(...v);p.fillRect(x-size/2,y-size/2,size,size)}
        }
      }
      for(const [a,b] of grid.edges){
        const start=nodes.get(a),end=nodes.get(b);
        if(!start||!end)continue;
        drawLine(p,[[start.x,start.y],[end.x,end.y]],'#71869f',mini?1.5:2,[5,5]);
        const [x,y]=point(start.x,start.y),[x2,y2]=point(end.x,end.y);
        if(!mini&&Math.hypot(x-x2,y-y2)>48){
          p.save();p.translate((x+x2)*.5,(y+y2)*.5);p.rotate(Math.atan2(y2-y,x2-x));
          p.beginPath();p.moveTo(-4,-4);p.lineTo(3,0);p.lineTo(-4,4);p.stroke();p.restore();
        }
      }
      caches.set(canvas,{key,grid,base});
    }
    ctx.drawImage(caches.get(canvas).base,0,0,width,height);
    drawLine(ctx,frame.trace,mint,mini?2:3.5);
    if(paths)drawLine(ctx,frame.plan,orange,mini?2:3.2,[7,5]);
    function circle(x,y,r,fill,stroke){
      ctx.beginPath();ctx.arc(x,y,r,0,2*Math.PI);ctx.fillStyle=fill;ctx.fill();
      if(stroke){ctx.strokeStyle=stroke;ctx.lineWidth=1.6;ctx.stroke()}
    }
    const radius=mini?Math.min(10,height*.079):width<500?8.5:12;
    let last=[];
    for(const n of nodes.values()){
      const [x,y]=point(n.x,n.y);
      const selected=big&&n.name===$('point').value;
      const focus=n.name===frame.destination;
      if(!selected&&!focus&&last.some(([u,v])=>Math.hypot(u-x,v-y)<2*radius)){
        circle(x,y,2,'#cfdeee');continue;
      }
      last.push([x,y]);
      if(selected)circle(x,y,radius+4,'#52d8ef17','#fff');
      circle(x,y,radius,focus?mint:'#1b2734',focus?'#aefff6':'#7993aa');
      ctx.fillStyle=focus?'#061c18':'#ecf2f9';ctx.font='600 '+Math.max(9,Math.round(radius*1.12))+'px Segoe UI, sans-serif';
      ctx.fillText(n.name.replace('号点',''),x,y+.6);
    }
    if(risks&&!mini){
      for(const [mx,my] of frame.alerts||[]){
        const [x,y]=point(mx,my);circle(x,y,5,'#ff686963','#ff898a');
      }
    }
    const pose=frame.pose;
    if(pose){
      const [x,y]=point(pose.x,pose.y);
      ctx.save();ctx.translate(x,y);ctx.rotate(-pose.yaw);
      if(mini)ctx.scale(.7,.7);
      ctx.shadowBlur=15;ctx.shadowColor='#08daba';
      circle(0,0,15,'#0d6259','#59ffe5');ctx.shadowBlur=0;
      ctx.beginPath();ctx.moveTo(12,0);ctx.lineTo(-7,-8);ctx.lineTo(-4,0);ctx.lineTo(-7,8);ctx.closePath();ctx.fillStyle='white';ctx.fill();
      ctx.restore();
    }
    if(big&&frame.trace?.length>=2&&typeof frame.trailActive==='boolean'){
      const start=point(...frame.trace[0]),end=point(...frame.trace.at(-1));
      const dist=Math.hypot(start[0]-end[0],start[1]-end[1]);
      const joint=!frame.trailActive&&dist<=Math.max(40,Math.min(.2*scale,68));
      // Offset from the measured positions, leaving nodes and the live heading visible.
      function badge(anchors,label,color,above){
        const [x,y]=anchors.at(-1);
        if(anchors.every(([a,b])=>a<0||a>width||b<0||b>height))return;
        ctx.save();ctx.font='600 12px Microsoft YaHei, sans-serif';
        const w=Math.ceil(ctx.measureText(label).width)+18;
        const cx=Math.max(w/2+5,Math.min(width-w/2-5,x));
        const cy=(above&&y>=49)||y>height-56?y-34:y+34;
        ctx.strokeStyle=color;ctx.fillStyle='#0b1720';ctx.lineWidth=1.5;
        for(const [a,b] of anchors){
          const d=Math.hypot(cx-a,cy-b)||1;
          ctx.beginPath();ctx.moveTo(a+(cx-a)*17/d,b+(cy-b)*17/d);
          ctx.lineTo(cx,cy);ctx.stroke();
          ctx.beginPath();ctx.arc(a,b,17,0,2*Math.PI);ctx.stroke();
        }
        ctx.beginPath();ctx.roundRect(cx-w/2,cy-11,w,22,7);ctx.fill();ctx.stroke();
        ctx.fillStyle=color;ctx.fillText(label,cx,cy+.5);ctx.restore();
      }
      if(joint)badge([start,end],'起 · 终',mint,true);
      else{
        badge([start],'起',mint,start[1]<=end[1]);
        if(!frame.trailActive)badge([end],'终','#ffd18a',start[1]>end[1]);
      }
    }
    if(big){
      const size=[.1,.2,.5,1,2,5,10,20,50,100].filter(x=>x*scale<110).at(-1);
      if(size){
        ctx.lineWidth=2;ctx.fillStyle='#adc2d5';ctx.fillRect(18,height-22,scale*size,2);
        ctx.font='12px Segoe UI';ctx.fillText(size+' m',18+size*scale/2,height-33);
      }
    }
  }
  function draw(){
    for(const id of ['bigMap','miniCanvas','replayMap'])paint($(id));
    $('zoomIn').disabled=zoom>=6;$('zoomOut').disabled=zoom<=1;
  }
  function fit(z,x,y){
    zoom=Math.max(1,Math.min(6,z));
    const limit=(v,m)=>Math.sign(v)*Math.min(Math.abs(v),m*(zoom-1)/2);
    dx=limit(x,$('bigMap').clientWidth);dy=limit(y,$('bigMap').clientHeight);draw();
  }
  const c=$('bigMap');
  // Keep the world point under the pointer fixed, subject to the map bounds.
  function zoomAt(z,x=0,y=0){
    const next=Math.max(1,Math.min(6,z)), ratio=next/zoom;
    fit(next,x+(dx-x)*ratio,y+(dy-y)*ratio);
  }
  c.addEventListener('wheel',e=>{
    if(!grid||!e.deltaY||e.ctrlKey||e.metaKey)return;
    e.preventDefault();
    if(drag)return;
    const box=c.getBoundingClientRect();
    const unit=e.deltaMode===1?16:e.deltaMode===2?box.height:1;
    const delta=Math.max(-200,Math.min(200,e.deltaY*unit));
    zoomAt(zoom*Math.exp(-delta*.002),e.clientX-box.left-box.width/2,e.clientY-box.top-box.height/2);
  },{passive:false});
  c.onpointerdown=e=>{
    if(e.button!==0||drag)return;
    drag={x:e.clientX,y:e.clientY,dx,dy};c.setPointerCapture(e.pointerId);
  };
  c.onpointermove=e=>{if(drag)fit(zoom,drag.dx+e.clientX-drag.x,drag.dy+e.clientY-drag.y)};
  c.onpointercancel=()=>drag=null;
  c.onpointerup=e=>{
    if(!drag)return;
    const select=Math.hypot(e.clientX-drag.x,e.clientY-drag.y)<6;drag=null;
    if(!select||!projection)return;
    const box=c.getBoundingClientRect();
    let nearest=24,picked=null;
    for(const n of nodes.values()){
      const [x,y]=projection.point(n.x,n.y);
      const d=Math.hypot(x+box.left-e.clientX,y+box.top-e.clientY);
      if(d<nearest){picked=n;nearest=d}
    }
    if(picked){$('point').value=picked.name;$('point').dispatchEvent(new Event('change'))}
  };
  $('zoomIn').onclick=()=>zoomAt(zoom+.5);
  $('zoomOut').onclick=()=>zoomAt(zoom-.5);
  $('fit').onclick=()=>fit(1,0,0);
  new ResizeObserver(draw).observe(c);
  for(const id of ['miniCanvas','replayMap'])new ResizeObserver(draw).observe($(id));
  return {
    load,draw,angle,wrap,get grid(){return grid},get nodes(){return nodes},
    get options(){return {layer,paths,risks}},
    setOptions(o){layer=o.layer;paths=o.paths;risks=o.risks;draw()},
    update(f){frame=f;draw()}
  };
})();
