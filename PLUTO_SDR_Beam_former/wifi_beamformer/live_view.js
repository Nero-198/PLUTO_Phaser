'use strict';
const $=id=>document.getElementById(id);
let current=null, busy=false, polling=true, sessionKey='', positionKey='', plotKey='', heatKey='', heatCanvas=null, phasePlanKey='', selectedAlias=null, averageApplied=null;
const angleLabel=a=>Number.isFinite(a)?a.toFixed(2)+'°':'同相となる方位解なし';
let pollTimer=null, lastDisplayTime=0, displayPeriod=0;
const names={idle:'待機中',starting:'接続中',running:'連続測定中',stopping:'停止処理中',stopped:'停止・保存済み',error:'エラーで停止'};
function message(text){$('error').textContent=text;$('error').hidden=!text;}
async function post(path,body={}){
  const response=await fetch('/api/'+path,{method:'POST',headers:{'Content-Type':'application/json','X-Control-Token':TOKEN},body:JSON.stringify(body)});
  const result=await response.json();if(!response.ok)throw Error(result.error||'操作に失敗しました');return result;
}
function averageInput(){const raw=$('averageCount').value,n=Number(raw);if(raw===''||!Number.isInteger(n)||n<0||n>50)throw Error('平均回数は0（累積）または1〜50の整数です');return n;}
function configuration(){return {average_count:averageInput(),mode:$('mode').value,phase_states:+$('phaseStates').value,representative_width_deg:+$('representativeWidth').value,include_no_angle:$('includeNoAngle').checked,include_endfire:$('includeEndfire').checked,center_mhz:+$('center').value,angle_deg:+$('beam').value,angle_step:+$('step').value,spacing_m:+$('spacing').value,samples:+$('samples').value,port:$('port').value,uri:$('uri').value,rx_gain:+$('gain').value,attenuation_db:+$('att').value,lna:$('lna').value,offset_deg:+$('offset').value,simulate:$('source').value==='simulate',label:$('label').value};}
function action(id,fn){$(id).onclick=async()=>{try{message('');await fn();await poll();}catch(e){message(e.message);}};}
action('start',()=>post('start',configuration()));action('stop',()=>post('stop'));
action('move',()=>post('move'));action('position',()=>post('position',{label:$('label').value}));
action('applyAverage',()=>post('average',{count:averageInput()}));
action('reference',()=>post('reference',{id:'current'}));action('save',()=>post('save'));
action('shutdown',async()=>{polling=false;await post('shutdown');$('status').textContent='アプリ終了';$('start').disabled=true;});
function plotLine(id,x,values,reference=null,label=''){
  const c=$(id),q=c.getContext('2d'),w=c.width,h=c.height;q.clearRect(0,0,w,h);q.font='12px sans-serif';q.fillStyle='#526b7c';
  const valid=[...(values||[]),...(reference||[])].filter(v=>v!==null&&Number.isFinite(v));
  if(!valid.length){q.fillText('データ待ち',40,60);return;}
  let low=Math.min(...valid),high=Math.max(...valid);if(high-low<2){low-=1;high+=1;}
  const x0=55,y0=20,pw=w-75,ph=h-65;
  for(let k=0;k<=4;k++){const yy=y0+ph*k/4;q.strokeStyle='#e1e9f0';q.beginPath();q.moveTo(x0,yy);q.lineTo(w-20,yy);q.stroke();q.fillText((high-(high-low)*k/4).toFixed(1),3,yy+4);}
  q.fillText(Number(x[0]??0).toFixed(2),x0,h-15);q.fillText(Number(x[x.length-1]??0).toFixed(2),w-80,h-15);q.fillText(label,w/2-35,h-2);
  for(const [series,color] of [[reference,'#e48224'],[values,'#1477bb']]){
    if(!series)continue;q.strokeStyle=color;q.lineWidth=1.5;q.beginPath();let pen=false;
    series.forEach((v,i)=>{if(v===null||!Number.isFinite(v)){pen=false;return;}const xx=x0+pw*(x.length>1?(x[i]-x[0])/(x[x.length-1]-x[0]):.5),yy=y0+ph*(high-v)/(high-low);if(pen)q.lineTo(xx,yy);else q.moveTo(xx,yy);pen=true;});q.stroke();
    if(series.length===1&&series[0]!==null){q.fillStyle=color;q.beginPath();q.arc(x0,y0+ph*(high-series[0])/(high-low),3,0,7);q.fill();}
  }
}
function color(v,delta){
  if(delta){let t=Math.min(1,Math.abs(v)/15),p=Math.round(245*(1-t));return v>=0?`rgb(255,${p},${p})`:`rgb(${p},${p},255)`;}
  const t=Math.max(0,Math.min(1,(v+75)/55)),channel=x=>Math.round(255*Math.max(0,Math.min(1,1.5-Math.abs(x))));return `rgb(${channel(4*t-3)},${channel(4*t-2)},${channel(4*t-1)})`;
}
function angleRows(s){
  if(s.phase_plan?.length&&$('angleDisplay').value==='all')return s.phase_plan.flatMap((p,i)=>(p.response_peak_angles_deg?.length?p.response_peak_angles_deg:p.equivalent_angles_deg).map(a=>({angle:a,index:i}))).sort((a,b)=>a.angle-b.angle);
  return s.angles.map((a,i)=>({angle:a,index:i})).filter(r=>Number.isFinite(r.angle));
}
// Radius is a fixed dB scale, not a signed radius or a per-frame normalization.
function powerPolarPoint(angle,value){
  if(!Number.isFinite(angle)||angle < -90||angle > 90||!Number.isFinite(value))return null;
  const radius=250*Math.max(0,Math.min(1,(value+75)/55)),radians=angle*Math.PI/180;
  return {x:400+radius*Math.sin(radians),y:300-radius*Math.cos(radians)};
}
function drawPowerPolar(s,rows){
  const c=$('powerPolar'),q=c.getContext('2d');
  q.clearRect(0,0,c.width,c.height);q.font='14px sans-serif';q.lineWidth=1;q.textAlign='center';
  // Only the measured front hemisphere is drawn. No closed polygon across its ends.
  for(let k=1;k<=5;k++){
    const r=250*k/5;q.strokeStyle='#dbe5ed';q.beginPath();q.arc(400,300,r,Math.PI,2*Math.PI);q.stroke();
    q.fillStyle='#526b7c';q.fillText(String(-75+11*k),400-r,322);
  }
  q.fillText('-75',400,322);
  for(const angle of [-90,-60,-30,0,30,60,90]){
    const a=angle*Math.PI/180;q.strokeStyle='#e1e9f0';q.beginPath();q.moveTo(400,300);q.lineTo(400+250*Math.sin(a),300-250*Math.cos(a));q.stroke();
    q.fillStyle='#526b7c';q.fillText((angle>0?'+':'')+angle+'°',400+278*Math.sin(a),300-278*Math.cos(a)+5);
  }
  q.fillStyle='#526b7c';q.fillText('半径：受信PSD [dB(ADC count²/Hz)]',400,355);
  const visible=rows.filter(r=>Number.isFinite(r.angle)&&r.angle>=-90&&r.angle<=90).slice().sort((a,b)=>a.angle-b.angle);
  let clipped=0;
  for(const [values,color,dashed] of [[s.reference_angle_response,'#e48224',true],[s.angle_response,'#1477bb',false]]){
    if(!values)continue;
    const points=visible.map(r=>{const v=values[r.index];if(Number.isFinite(v)&&(v < -75||v > -20))clipped++;return powerPolarPoint(r.angle,v);});
    q.strokeStyle=color;q.lineWidth=2;q.setLineDash(dashed?[6,4]:[]);q.beginPath();let pen=false;
    for(const p of points){if(!p){pen=false;continue;}if(pen)q.lineTo(p.x,p.y);else q.moveTo(p.x,p.y);pen=true;}q.stroke();q.setLineDash([]);
    q.fillStyle=color;for(const p of points){if(!p)continue;q.beginPath();q.arc(p.x,p.y,dashed?3.5:2.5,0,2*Math.PI);if(dashed)q.stroke();else q.fill();}
  }
  const valid=visible.filter(r=>Number.isFinite(s.angle_response[r.index]));
  const frequency=s.frequency_mhz[s.selected_frequency_index].toFixed(3);
  const average=s.average_count?`直近${s.average_count}回平均`:'累積平均';
  $('powerPolarInfo').textContent=`${frequency} MHz / ${$('view').value==='last'?'各設定の直近値':average} / 方位点 ${valid.length}/${visible.length}`;
  $('powerPolarNote').textContent=(valid.length?'点は取得した設定の対応方位、線は点同士を結ぶ表示です。':'選択周波数のデータ待ち。')+(clipped?` 目盛り範囲外の${clipped}点は中心または外周に表示しています。`:'');
  c.setAttribute('aria-label',`${frequency} MHzの方位別受信PSD。上0度、左マイナス90度、右プラス90度。${valid.length}方位点。強いほど外側。`);
}
function drawColorbar(delta){
  const c=$('colorbar'),q=c.getContext('2d'),lo=delta?-15:-75,hi=delta?15:-20;
  q.clearRect(0,0,c.width,c.height);
  for(let i=0;i<870;i++){q.fillStyle=color(lo+(hi-lo)*i/869,delta);q.fillRect(85+i,3,1,14);}
  q.font='13px sans-serif';q.fillStyle='#526b7c';q.textAlign='center';
  for(let i=0;i<=5;i++)q.fillText((lo+(hi-lo)*i/5).toFixed(0),85+870*i/5,34);
  q.fillText(delta?'平均 / 比較基準 [dB]':'受信PSD [dB(ADC count²/Hz)] — jet',520,54);
}
function angleEdges(angles){
  if(angles.length===1)return [Math.max(-90,angles[0]-.5),Math.min(90,angles[0]+.5)];
  return [Math.max(-90,angles[0]-(angles[1]-angles[0])/2),...angles.slice(1).map((a,i)=>(a+angles[i])/2),Math.min(90,angles.at(-1)+(angles.at(-1)-angles.at(-2))/2)];
}
function drawHeat(s){
  const waterfall=s.mode==='fixed'&&$('view').value==='last'&&s.waterfall?.length;
  const heat=waterfall?s.waterfall:s.heat,frequencies=waterfall?s.frequency_mhz:s.heat_frequency_mhz;
  const c=$('heat'),q=c.getContext('2d'),rows=heat.length,cols=heat[0].length,x0=85,y0=20,w=870,h=220,delta=$('view').value==='delta';
  q.clearRect(0,0,c.width,c.height);
  const key=JSON.stringify([s.output,s.position_id,s.total_frames,$('view').value,s.reference_label,s.heat]);
  if(heatKey!==key||!heatCanvas){
  heatKey=key;const off=document.createElement('canvas');
  off.width=waterfall?cols:rows;off.height=waterfall?rows:cols;const o=off.getContext('2d');
  for(let a=0;a<rows;a++)for(let f=0;f<cols;f++){
    o.fillStyle=heat[a][f]===null?'#cdd6df':color(heat[a][f],delta);
    o.fillRect(waterfall?f:a,waterfall?rows-1-a:cols-1-f,1,1);
  }
  heatCanvas=off;
  }
  q.imageSmoothingEnabled=false;const axis=angleRows(s),axisAngles=axis.map(r=>r.angle);if(!waterfall&&!axis.length){q.fillStyle='#526b7c';q.fillText('同相となる方位解がありません。位相指令とスペクトルを確認してください。',40,80);return;}const bounds=angleEdges(axisAngles),position=angle=>(angle-bounds[0])/(bounds.at(-1)-bounds[0]);
  if(waterfall)q.drawImage(heatCanvas,x0,y0,w,h);else for(let a=0;a<axis.length;a++)q.drawImage(heatCanvas,axis[a].index,0,1,cols,x0+w*position(bounds[a]),y0,w*(position(bounds[a+1])-position(bounds[a])),h);q.fillStyle='#526b7c';q.font='13px sans-serif';
  q.textAlign='center';
  for(let i=0;i<=4;i++){
    const index=Math.round(((waterfall?cols:axis.length)-1)*i/4);
    q.fillText(waterfall?frequencies[index].toFixed(2):axisAngles[index].toFixed(2)+'°',x0+w*(waterfall?(index+.5)/cols:position(axisAngles[index])),y0+h+22);
  }
  if(waterfall){
    q.textAlign='right';q.fillText('最新',x0-8,y0+12);
    q.fillText('-'+(s.waterfall_times[rows-1]-s.waterfall_times[0]).toFixed(1)+'s',x0-8,y0+h);
    for(let i=1;i<rows;i++)if(s.waterfall_positions[i]!==s.waterfall_positions[i-1]){q.strokeStyle='white';q.beginPath();q.moveTo(x0,y0+h*(1-i/rows));q.lineTo(x0+w,y0+h*(1-i/rows));q.stroke();}
  }else{
    q.textAlign='right';
    for(let i=0;i<=4;i++){const fi=Math.round((cols-1)*i/4);q.fillText(frequencies[fi].toFixed(2),x0-8,y0+h*(1-(fi+.5)/cols)+4);}
    q.save();q.translate(15,y0+h/2);q.rotate(-Math.PI/2);q.textAlign='center';q.fillText('RF frequency [MHz]',0,0);q.restore();
    const cursor=s.scan_cursor;
    if(cursor){
      const cursors=axis.filter(r=>r.index===cursor.angle_index);
      for(const point of cursors){const x=x0+w*position(point.angle);
      q.strokeStyle=s.status==='running'?'#e67e16':'#8294a4';q.lineWidth=3;
      q.beginPath();q.moveTo(x-7,y0+h+41);q.lineTo(x,y0+h+30);q.lineTo(x+7,y0+h+41);q.stroke();
      q.save();q.setLineDash([3,4]);q.lineWidth=1;q.beginPath();q.moveTo(x,y0);q.lineTo(x,y0+h);q.stroke();q.restore();}
      q.textAlign='left';q.fillStyle='#9c510d';q.fillText(`${s.status==='running'?'取得中':'最終位置'} ${angleLabel(cursor.angle_deg)} / ${cursor.center_mhz.toFixed(1)} MHz (${cursor.tile_index+1}/${cursor.tile_count})`,x0,322);
    }
  }
  q.textAlign='center';q.fillStyle='#526b7c';q.fillText(waterfall?'RF frequency [MHz]':(s.phase_plan?.length?($('angleDisplay').value==='all'?'対応方位 [°]（全候補・同じ測定の再配置）':'代表方位 [°]（実測位相表から計算）'):'設定方位 [°]  −90° → +90°'),x0+w/2,298);q.textAlign='left';
  $('heatLegend').textContent=delta?'青 −15 dB ← 白 0 dB → 赤 +15 dB / 灰：比較可能なデータなし':(waterfall?'時間×周波数（上が最新、白線は位置切替） / ':'横：方位・縦：周波数 / ')+'jet：青 −75 → 赤 −20 dB(ADC count²/Hz) / 灰：未取得';
}

function drawPhase(s){
  const p=s.phase_state,valid=p&&Number.isFinite(p.ch1)&&Number.isFinite(p.ch2);
  $('phaseHands').setAttribute('visibility',valid?'visible':'hidden');
  if(!valid){$('phaseRF').textContent='';$('phaseAliases').textContent='';$('phaseValues').textContent='位相指令の確認待ち / 切替中';$('phaseStatus').textContent='両CHの設定応答が揃うまで針を表示しません。';return;}
  $('phaseCh1').setAttribute('transform',`rotate(${-p.ch1} 150 150)`);
  $('phaseCh2').setAttribute('transform',`rotate(${-p.ch2} 150 150)`);
  $('phaseHands').setAttribute('opacity',p.state==='safe'?'0.4':'1');
  const relative=((p.ch2-p.ch1+540)%360)-180;
  $('phaseRF').textContent=p.relative_rf_deg===undefined?'':`実測表からのRF位相差 ${p.relative_rf_deg.toFixed(2)}°（現在のRF位相の実測ではありません）`;
  $('phaseAliases').textContent=p.equivalent_angles_deg?'対応方位候補 [°]：'+(p.equivalent_angles_deg.length?p.equivalent_angles_deg.map(a=>a.toFixed(2)).join(', '):'±90°内に同相となる方位解なし'):'';
  if(p.response_peak_angles_deg?.length)$('phaseAliases').textContent='端方向の配列モデル最大 [°]：'+p.response_peak_angles_deg.join(', ')+'（完全同相ではありません）';
  $('phaseValues').textContent=`CH1 ${p.ch1.toFixed(1)}° / CH2 ${p.ch2.toFixed(1)}° / 指令差 ${relative.toFixed(1)}°`;
  $('phaseStatus').textContent=(p.state==='safe'?'停止・SAFE確認済み':p.state==='simulation'?'模擬指令（実機操作なし）':`両CHの設定応答を確認 / 設定方位 ${angleLabel(p.angle_deg)} / 中心 ${p.center_mhz.toFixed(1)} MHz`)+ '。0°は右、正方向は反時計回り。青：CH1、橙：CH2。';
}
function render(s){
  current=s;$('status').textContent=(s.simulation?'模擬データ / ':'')+(names[s.status]||s.status);$('status').className='badge '+s.status;
  const active=['starting','running','stopping'].includes(s.status);$('settings').disabled=active;$('start').disabled=active;$('stop').disabled=!active||s.status==='stopping';
  $('applyAverage').disabled=!s.angles||['starting','stopping'].includes(s.status);
  for(const id of ['position','move','reference','save'])$(id).disabled=s.status!=='running';if(s.error)message(s.error);if(!s.angles)return;
  if(sessionKey!==s.output){sessionKey=s.output;selectedAlias=null;const cfg=s.configuration||{};const mapping={mode:'mode',phase_states:'phaseStates',representative_width_deg:'representativeWidth',center_mhz:'center',angle_deg:'beam',angle_step:'step',spacing_m:'spacing',samples:'samples',port:'port',uri:'uri',rx_gain:'gain',attenuation_db:'att',lna:'lna',offset_deg:'offset'};for(const [key,id] of Object.entries(mapping))if(cfg[key]!==undefined)$(id).value=cfg[key];if(cfg.include_no_angle!==undefined)$('includeNoAngle').checked=cfg.include_no_angle;$('includeEndfire').checked=cfg.include_endfire??false;$('source').value=s.simulation?'simulate':'hardware';$('angleSelect').max=s.angles.length-1;$('angleSelect').value=Math.floor(s.angles.length/2);$('freqSelect').max=s.frequency_mhz.length-1;$('freqSelect').value=Math.floor(s.frequency_mhz.length/2);}
  const ai=s.selected_angle_index,fi=s.selected_frequency_index;
  if(averageApplied!==s.average_count){averageApplied=s.average_count;$('averageCount').value=s.average_count??0;}
  const ap=s.average_progress;if(ap)$('averageProgress').textContent=s.average_count?`直近${s.average_count}回平均 / 全設定の取得数 ${ap.min}〜${ap.max}/${s.average_count}回 / 選択セル ${ap.selected}/${s.average_count}回 / 必要回数に到達 ${(100*ap.complete_fraction).toFixed(0)}%`:`累積平均 / 全設定の取得数 ${ap.min}〜${ap.max}回 / 選択セル ${ap.selected}回`; 
  $('angleText').textContent=angleLabel(selectedAlias??s.angles[ai]);$('freqText').textContent=s.frequency_mhz[fi].toFixed(3)+' MHz';
  $('positionName').textContent=s.label+(s.moving?' / 移動中':'');$('power').textContent=s.last_frame?.power_db?.toFixed(2)??'—';$('frames').textContent=s.frames;
  $('age').textContent=s.last_frame?.unix_s?Math.max(0,Date.now()/1000-s.last_frame.unix_s).toFixed(1)+' s':'—';$('referenceName').textContent='比較基準：'+(s.reference_label||'未設定')+(s.reference_label&&s.reference_average_count!==undefined?' / '+(s.reference_average_count?s.reference_average_count+'回平均':'累積平均'):'');$('progress').value=s.progress;
  $('scanStatus').textContent=s.mode==='fixed'?`固定ビーム / 各取得 ${s.last_frame?.exposure_ms?.toFixed(2)??'—'} ms / 画面更新の設定 ${Number($('refresh').value)/1000}秒`:`周回 ${(s.progress*100).toFixed(1)}% / 完了 ${s.cycles}周 / この位置で取得済み ${(s.coverage*100).toFixed(1)}% / 前回1周 ${s.cycle_seconds?.toFixed(1)??'—'}秒 / ${s.mode==='pairs'?`単一BW・LO固定 / 両CH ${s.angles.length}組`:['angle','phase'].includes(s.mode)?'単一BW・LO固定 / CH1 0°固定':'各BWで−90°→＋90°、完了後にLO切替'}`;
  const selection=s.selection_summary;$('selectionSummary').textContent=selection?`${selection.width_deg?selection.width_deg+'°幅の代表設定':'全設定'}：方位あり ${selection.angle_settings}組 ＋ 端方向 ${selection.endfire_settings||0}組 ＋ 方位解なし ${selection.no_angle_selected}組 ＝ ${selection.selected_settings}組/周（元 ${selection.original_settings}組）。角度は代表設定の計算値を表示。`:'';
  drawPhase(s);drawHeat(s);drawColorbar($('view').value==='delta');
  $('phasePlanPanel').hidden=!s.phase_plan?.length;
  const planKey=JSON.stringify(s.phase_plan||[]);
  if(planKey!==phasePlanKey){phasePlanKey=planKey;$('phasePlanBody').replaceChildren();for(const p of s.phase_plan||[]){const tr=document.createElement('tr');for(const value of [p.representative_bins?.map(b=>b.center_deg+'°').join(', ')||'—',p.ch1_command_deg.toFixed(1)+'°',p.ch2_command_deg.toFixed(1)+'°',p.actual_relative_deg.toFixed(2)+'°',angleLabel(p.angle_deg),(p.response_peak_angles_deg?.length?p.response_peak_angles_deg.join(', ')+' / 端方向のモデル最大・残差 '+p.endfire_residual_deg.toFixed(2)+'°':p.equivalent_angles_deg.length?p.equivalent_angles_deg.map(a=>a.toFixed(2)).join(', '):'±90°内に同相となる方位解なし')]){const td=document.createElement('td');td.textContent=value;tr.appendChild(td);}$('phasePlanBody').appendChild(tr);}}

  const nextPlotKey=JSON.stringify([s.output,s.position_id,s.total_frames,s.average_count,$('view').value,$('angleDisplay').value,ai,fi,s.reference_spectrum,s.reference_angle_response]);
  if(plotKey!==nextPlotKey){
  plotKey=nextPlotKey;plotLine('spectrum',s.frequency_mhz,s.spectrum,s.reference_spectrum,'MHz');const responseRows=angleRows(s);plotLine('response',responseRows.map(r=>r.angle),responseRows.map(r=>s.angle_response[r.index]),s.reference_angle_response?responseRows.map(r=>s.reference_angle_response[r.index]):null,s.phase_plan?.length?'対応方位 [°]':'設定方位 [°]');
  drawPowerPolar(s,responseRows);
  const history=s.history||[];plotLine('timeline',history.map(r=>r[0]-(history[0]?.[0]||0)),history.map(r=>r[1]),null,'経過 [s]');
  const q=$('timeline').getContext('2d');for(let i=1;i<history.length;i++)if(history[i][2]!==history[i-1][2]){const x=55+925*i/Math.max(1,history.length-1);q.strokeStyle='#c48222';q.beginPath();q.moveTo(x,20);q.lineTo(x,195);q.stroke();}
  }
  $('details').textContent=`${s.pending?'操作を反映中 / ':''}設定方位 ${s.last_frame?.angle_deg?.toFixed(2)??'—'}° / 観測中心 ${s.last_frame?.center_mhz??'—'} MHz / CH1 ${s.last_frame?.ch1??'—'}°・CH2 ${s.last_frame?.ch2??'—'}° / 間隔 ${s.settings.spacing_m} m / RXゲイン ${s.settings.rx_gain} dB / ATT ${s.settings.attenuation_db} dB`;
  $('output').textContent='自動保存先：'+s.output;$('finalState').textContent=s.final_state?'終了状態：'+s.final_state:'';
  const key=JSON.stringify(s.positions.map(p=>[p.id,p.label,p.frames,p.average_count]));if(key!==positionKey){positionKey=key;$('positions').replaceChildren();s.positions.forEach(p=>{const b=document.createElement('button');b.textContent=p.label+' / '+p.frames+'取得 / '+(p.average_count?p.average_count+'回平均':'累積平均');b.onclick=async()=>{try{await post('reference',{id:String(p.id)});}catch(e){message(e.message);}};$('positions').appendChild(b);});}
}
async function poll(){
  if(busy||!polling)return;clearTimeout(pollTimer);busy=true;const started=performance.now();
  try{const r=await fetch(`/api/state?view=${$('view').value}&angle=${$('angleSelect').value}&frequency=${$('freqSelect').value}`);if(!r.ok)throw Error('状態取得に失敗しました');render(await r.json());const now=performance.now();if(lastDisplayTime){const interval=now-lastDisplayTime;displayPeriod=displayPeriod?0.8*displayPeriod+0.2*interval:interval;}lastDisplayTime=now;$('refreshStats').textContent=`実更新 ${displayPeriod?(1000/displayPeriod).toFixed(1):'—'} 回/秒 / 通信・描画 ${(now-started).toFixed(0)} ms`;}
  catch(e){if(polling){$('status').textContent='アプリに接続できません';message(e.message+'。サーバーが終了した場合は起動し直してください。');}}
  finally{busy=false;if(polling)pollTimer=setTimeout(poll,Math.max(0,Number($('refresh').value)-(performance.now()-started)));}
}
for(const id of ['view','angleSelect','freqSelect','angleDisplay'])$(id).oninput=()=>{if(id==='angleSelect'||id==='angleDisplay')selectedAlias=null;poll();};
$('heat').onclick=e=>{if(!current?.angles)return;const r=e.target.getBoundingClientRect(),x=(e.clientX-r.left)*1000/r.width,y=(e.clientY-r.top)*340/r.height;
  if(x<85||x>955||y<20||y>240)return;
  const waterfall=current.mode==='fixed'&&$('view').value==='last';
  if(!waterfall){const axis=angleRows(current);if(!axis.length)return;const bounds=angleEdges(axis.map(r=>r.angle)),a=bounds[0]+(x-85)/870*(bounds.at(-1)-bounds[0]);let index=bounds.findIndex((v,i)=>i>0&&v>a)-1;if(index<0)index=axis.length-1;const row=axis[index];$('angleSelect').value=row.index;selectedAlias=row.angle;}
  $('freqSelect').value=Math.max(0,Math.min(current.frequency_mhz.length-1,Math.floor((waterfall?(x-85)/870:1-(y-20)/220)*current.frequency_mhz.length)));poll();};

$('refresh').onchange=()=>{displayPeriod=0;lastDisplayTime=0;poll();};
poll();
