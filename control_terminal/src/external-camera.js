// Four point mapping from normalized image coordinates to the ground rectangle.
export function groundMatrix(points) {
  if (points.length !== 4) throw new Error("需要四个角点");
  for (let i=0; i<4; i++) {
    const [a,b,c] = [points[i], points[(i+1)%4], points[(i+2)%4]];
    if ((b[0]-a[0])*(c[1]-b[1])-(b[1]-a[1])*(c[0]-b[0]) >= -1e-7)
      throw new Error("请依次选择左近、右近、右远、左远角");
  }
  const rows = [];
  points.forEach(([x,y], i) => {
    const [u,v] = [[0,0],[1,0],[1,1],[0,1]][i];
    rows.push([x,y,1,0,0,0,-u*x,-u*y,u], [0,0,0,x,y,1,-v*x,-v*y,v]);
  });
  for (let i=0; i<8; i++) {
    let pivot=i;
    for (let j=i+1; j<8; j++) if (Math.abs(rows[j][i])>Math.abs(rows[pivot][i])) pivot=j;
    [rows[i],rows[pivot]]=[rows[pivot],rows[i]];
    const factor=rows[i][i];
    if (Math.abs(factor)<1e-10) throw new Error("角点过近，请重新标定");
    rows[i]=rows[i].map(n=>n/factor);
    for (let j=0; j<8; j++) if (i!==j) {
      const k=rows[j][i];
      rows[j]=rows[j].map((n,c)=>n-k*rows[i][c]);
    }
  }
  return [...rows.map(row=>row[8]),1];
}
export function projectGround(m, [x,y]) {
  const w=m[6]*x+m[7]*y+1;
  const u=(m[0]*x+m[1]*y+m[2])/w, v=(m[3]*x+m[4]*y+m[5])/w;
  return Number.isFinite(u+v) && u>=-1e-6 && u<=1.000001 && v>=-1e-6 && v<=1.000001
    ? [Math.max(0,Math.min(1,u)),Math.max(0,Math.min(1,v))] : null;
}
export class ExternalCamera {
  constructor(elements) {
    this.e=elements;
    this.active=false;
    this.points=[];
    this.matrix=null;
    this.query=null;
    this.frame=null;
    this.generation=0;
    this.selecting=false;
    this.overlay=elements["external-overlay"];
    this.image=elements["robot-video"];
    elements["ground-start"].onclick=()=>{
      this.points=[]; this.matrix=null; this.query=null; this.selecting=true;
      this.hint(); this.draw();
    };
    elements["ground-undo"].onclick=()=>{
      this.points.pop(); this.matrix=null; this.query=null; this.selecting=true;
      this.hint(); this.draw();
    };
    for (const id of ["ground-width","ground-depth"]) elements[id].oninput=()=>this.draw();
    this.overlay.onclick=e=>{
      if (!this.frame?.live || !this.rect) return;
      const box=this.overlay.getBoundingClientRect(), r=this.rect;
      const p=[(e.clientX-box.left-r.x)/r.w,(e.clientY-box.top-r.y)/r.h];
      if (p.some(v=>v<0||v>1)) return;
      if (this.selecting) {
        this.points.push(p);
        if (this.points.length===4) {
          try { this.matrix=groundMatrix(this.points); this.selecting=false; }
          catch(error) { this.points.pop(); this.e["ground-hint"].textContent=error.message; this.draw(); return; }
        }
        this.hint();
      } else if (this.matrix) this.query=p;
      this.draw();
    };
    new ResizeObserver(()=>this.draw()).observe(elements["video-stage"]);
  }
  hint() {
    this.e["ground-hint"].textContent=this.selecting
      ? "点击第 "+(this.points.length+1)+"点 · "+["左近角","右近角","右远角","左远角"][this.points.length]
      : "标定完成 · 点击地面查坐标，机位改变请重新标定";
  }
  setActive(active) {
    this.active=active; this.generation++;
    clearTimeout(this.timer);
    this.controller?.abort();
    this.frame=null;
    this.image.removeAttribute("src");
    this.image.hidden=true;
    this.e["external-ground"].hidden=!active;
    this.overlay.hidden=!active;
    this.e["video-placeholder"].hidden=false;
    if (active) this.poll(this.generation);
  }
  async poll(generation) {
    if (!this.active || generation!==this.generation) return;
    this.controller=new AbortController();
    const timeout=setTimeout(()=>this.controller?.abort(),2500);
    try {
      const response=await fetch("/external-camera/frame",{cache:"no-store",signal:this.controller.signal});
      if (!response.ok) throw new Error("外置摄像头服务未启动或暂不可用");
      const frame=await response.json();
      if (generation!==this.generation) return;
      const key=frame.reconnects+":"+frame.sequence;
      if (frame.live && frame.jpeg && key!==this.key) {
        const decoded=new Image();
        decoded.src="data:image/jpeg;base64,"+frame.jpeg;
        await decoded.decode();
        if (generation!==this.generation) return;
        this.image.src=decoded.src;
        this.key=key;
      }
      this.frame=frame;
      this.updated=performance.now();
      this.image.hidden=!frame.live;
      this.e["video-placeholder"].hidden=!!frame.live;
      this.e["video-status"].textContent="外置 · "+frame.status;
      this.stats();
      this.draw();
    } catch(error) {
      if (generation!==this.generation) return;
      this.frame=null; this.image.hidden=true; this.key=null;
      this.e["video-placeholder"].hidden=false;
      this.e["video-status"].textContent=error.name==="AbortError" ? "外置摄像头连接超时" : error.message;
      this.stats(); this.draw();
    } finally {
      clearTimeout(timeout);
      if (this.active && generation===this.generation) this.timer=setTimeout(()=>this.poll(generation),100);
    }
  }
  stats() {
    const f=this.frame, balls=f?.live ? f.balls : [];
    const score=Math.max(0,...balls.map(b=>b.confidence));
    this.e["fps-badge"].textContent=(f?.live ? f.fps.toFixed(1) : "0.0")+" FPS";
    this.e["vision-fps"].textContent=this.e["fps-badge"].textContent;
    this.e["vision-target"].textContent=balls.length ? balls.length+" 个网球" : "未发现";
    this.e["vision-confidence"].textContent=Math.round(score*100)+"%";
    this.e["latency-badge"].textContent=f?.live ? Math.round(f.ageMs)+" ms 帧龄" : "-- ms";
    this.e["ball-state"].textContent=balls.length ? balls.length+" 个网球" : "未发现";
    this.e["confidence-state"].textContent=Math.round(score*100)+"%";
    this.e["inference-state"].textContent=f?.live ? Math.round(f.inferenceMs)+" ms" : "-- ms";
    this.e["search-state"].textContent="外置观察";
  }
  draw() {
    if (!this.active) return;
    const canvas=this.overlay, box=canvas.getBoundingClientRect();
    canvas.width=Math.round(box.width); canvas.height=Math.round(box.height);
    const c=canvas.getContext("2d"), map=this.e["ground-map"], m=map.getContext("2d");
    m.clearRect(0,0,map.width,map.height);
    const iw=this.image.naturalWidth||16, ih=this.image.naturalHeight||9;
    const scale=Math.min(box.width/iw,box.height/ih);
    const r={x:(box.width-iw*scale)/2,y:(box.height-ih*scale)/2,w:iw*scale,h:ih*scale};
    this.rect=r;
    if (!this.frame?.live) return;
    const pixel=p=>[r.x+p[0]*r.w,r.y+p[1]*r.h];
    const dot=(ctx,x,y,color,radius=4)=>{
      ctx.fillStyle=color; ctx.beginPath(); ctx.arc(x,y,radius,0,Math.PI*2); ctx.fill();
    };
    c.strokeStyle="#19c9df"; c.lineWidth=2; c.font="13px sans-serif";
    if (this.points.length) {
      c.beginPath();
      this.points.forEach((p,i)=>{const [x,y]=pixel(p); if(i) c.lineTo(x,y); else c.moveTo(x,y);});
      if (this.matrix) c.closePath();
      c.stroke();
      this.points.forEach((p,i)=>{const [x,y]=pixel(p);dot(c,x,y,"#19c9df",8);c.fillStyle="#001722";c.fillText(i+1,x-4,y+4);});
    }
    const width=Number(this.e["ground-width"].value), depth=Number(this.e["ground-depth"].value);
    const metric=Number.isFinite(width+depth) && width>0 && depth>0;
    const sizes=metric ? [width,depth] : [1,1];
    const s=120/Math.max(...sizes), mw=s*sizes[0], mh=s*sizes[1], mx=(180-mw)/2,my=135;
    m.strokeStyle="#368a85"; m.fillStyle="#174a45";m.fillRect(mx,my-mh,mw,mh);m.strokeRect(mx,my-mh,mw,mh);
    m.fillStyle="#26374a";m.font="11px sans-serif";m.fillText("0,0",mx,my+12);m.fillText("Y ↑    X →",50,12);
    const label=p=>"("+ (p[0]*sizes[0]).toFixed(3)+", "+(p[1]*sizes[1]).toFixed(3)+")"+(metric?" m":"");
    let queryLabel=metric ? "米制坐标" : "相对坐标 0～1 · 示意比例";
    if (this.matrix && this.query) {
      const p=projectGround(this.matrix,this.query);
      queryLabel=p ? "查询 "+label(p) : "查询点在区域外";
      if(p) {const [x,y]=pixel(this.query);dot(c,x,y,"#ff8c29");dot(m,mx+p[0]*mw,my-p[1]*mh,"#ff8c29");}
    }
    this.e["ground-coordinate"].textContent=queryLabel;
    this.frame.balls.forEach((b,i)=>{
      const x=r.x+b.x*r.w,y=r.y+b.y*r.h;
      c.strokeStyle="#28d05c";c.strokeRect(x,y,b.width*r.w,b.height*r.h);
      let text="#"+(i+1)+" "+Math.round(b.confidence*100)+"%";
      if(this.matrix) {
        const p=projectGround(this.matrix,[b.x+b.width/2,b.y+b.height]);
        if(p) {text+=" "+label(p);dot(m,mx+p[0]*mw,my-p[1]*mh,"#18a854");m.fillStyle="#152e28";m.fillText(i+1,mx+p[0]*mw+5,my-p[1]*mh);}
      }
      const tx=Math.min(Math.max(2,x),Math.max(2,box.width-c.measureText(text).width-4)),ty=Math.max(15,y-5);
      c.strokeStyle="#001722";c.lineWidth=3;c.strokeText(text,tx,ty);c.fillStyle="#76ff8e";c.fillText(text,tx,ty);c.lineWidth=2;
    });
  }
}
