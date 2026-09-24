'use strict';
const $=id=>document.getElementById(id);
let current=null, busy=false, polling=true, sessionKey='', positionKey='', plotKey='', heatKey='', heatCanvas=null, phasePlanKey='', selectedAlias=null, averageApplied=null;
// Calibrated RF phases: unwrapped, negative sign, each channel zero normalized.
// Exported from phase_table.load_table; parity and source hash checked by test_beam_pattern.py.
const BEAM_PHASE_TABLE={"source":"reports/phase_frequency_sweep_20260727/phase_error_all_points.csv","sha256":"c09135d22db26b3e2d12aa00cb81bdf05cf2125a5d6bf529fdfc5706e37f179d","low_hz":2400000000.0,"high_hz":2500000000.0,"phase_deg":[[[-0.0,-20.01,-45.45,-65.981,-90.827,-114.152,-136.803,-157.51899999999998,-177.41199999999998,-197.55999999999997,-222.671,-243.149,-268.618,-291.43,-313.31899999999996,-333.94399999999996],[-0.0,-20.18,-45.059000000000005,-65.338,-89.444,-112.842,-135.77800000000002,-157.21800000000002,-177.46800000000002,-197.471,-222.306,-242.991,-267.74699999999996,-290.557,-312.61699999999996,-333.897]],[[-0.0,-20.637999999999998,-46.707,-67.706,-91.208,-110.604,-131.013,-152.562,-178.16400000000002,-198.656,-224.604,-245.82500000000002,-270.308,-289.359,-309.167,-330.35299999999995],[-0.0,-20.835,-46.023,-67.083,-89.48899999999999,-108.875,-129.56900000000002,-152.43900000000002,-178.002,-198.626,-223.572,-244.731,-268.158,-287.076,-307.121,-329.634]]]};
const angleLabel=a=>Number.isFinite(a)?a.toFixed(2)+'°':'同相となる方位解なし';
let pollTimer=null, lastDisplayTime=0, displayPeriod=0;
let freshnessKey='';
function durationLabel(seconds){
  if(!Number.isFinite(seconds))return '—';
  if(seconds<60)return seconds.toFixed(1)+'秒';
  const n=Math.round(seconds);if(n<3600)return Math.floor(n/60)+'分'+String(n%60).padStart(2,'0')+'秒';
  return Math.floor(n/3600)+'時間'+String(Math.floor(n%3600/60)).padStart(2,'0')+'分';
}
function timeRangeLabel(range){
  if(!range)return '未取得';
  const format=t=>new Date(t*1000).toLocaleString('ja-JP',{hour12:false});
  return `${format(range.oldest_unix_s)} 〜 ${format(range.newest_unix_s)}（幅 ${durationLabel(range.span_seconds)}）`;
}
function renderFreshness(s){
  const t=s.scan_timing,f=s.freshness;
  if(!t||!f){$('timingContext').textContent='時刻情報の取得待ち';return;}
  $('measuredCycle').textContent=t.last_complete_seconds===null?'未完了':durationLabel(t.last_complete_seconds);
  $('estimatedCycle').textContent=t.estimated_cycle_seconds===null?'推定待ち':durationLabel(t.estimated_cycle_seconds);
  $('remainingScan').textContent=!t.active?'停止中':t.estimate_overrun?'見込み時間を超過':t.remaining_seconds===null?'推定待ち':durationLabel(t.remaining_seconds);
  $('averageReadyEta').textContent=!s.average_count?'累積平均':s.moving?'平均一時停止':s.average_progress?.complete_fraction===1?'到達済み':!t.active?'停止中':t.average_ready_eta_seconds===null?'推定待ち':durationLabel(t.average_ready_eta_seconds);
  const basis={waiting:'3設定の取得完了後から推定します',partial_first_cycle:'初回の取得ペースから推定',completed_cycles:'直近の完了周回（最大3周）の中央値から推定'};
  $('timingContext').textContent=`${s.mode==='fixed'?'固定ビームの取得周期':'現在の周回'}：${t.completed_settings}/${t.total_settings}設定 ／ ${basis[t.estimate_source]||''}。推定はPC負荷やLO切替で変わります。`;
  $('selectedTimeRange').textContent=`選択セルの${$('view').value==='last'?'直近取得':'平均'}：${timeRangeLabel(f.selected_display)}`;
  $('positionTimeRange').textContent=`この位置の平均（取得済み設定全体）：${timeRangeLabel(f.position_average)}`;
  const key=JSON.stringify([s.output,s.position_id,s.total_frames,s.average_count,s.selected_tile_index,s.status,s.moving,Math.floor(f.server_unix_s)]);
  if(key===freshnessKey)return;freshnessKey=key;$('freshnessBody').replaceChildren();
  for(const band of f.bands){
    const tr=document.createElement('tr');if(band.tile_index===s.selected_tile_index)tr.className='selectedBand';
    const age=band.latest?`${durationLabel(band.latest.newest_age_seconds)} 〜 ${durationLabel(band.latest.oldest_last_age_seconds)}`:'未取得';
    for(const value of [`${band.low_mhz.toFixed(1)}〜${band.high_mhz.toFixed(1)}`,`${band.received_settings}/${band.total_settings}`,age,
      band.average?durationLabel(band.average.span_seconds):'未取得',band.average?durationLabel(band.average.newest_age_seconds):'未取得',
      `${band.average_min}〜${band.average_max}回`,s.average_count?`${band.ready_settings}/${band.total_settings}`:'目標なし']){
      const td=document.createElement('td');td.textContent=value;tr.appendChild(td);
    }$('freshnessBody').appendChild(tr);
  }
}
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
function beamRelativePhase(frequencyHz,ch1,ch2){
  const table=BEAM_PHASE_TABLE,t=(frequencyHz-table.low_hz)/(table.high_hz-table.low_hz);
  const a=ch1/22.5,b=ch2/22.5;
  if(!Number.isFinite(t)||t<0||t>1||!Number.isInteger(a)||!Number.isInteger(b)||a<0||b<0||a>15||b>15)return null;
  const phase=(ch,code)=>table.phase_deg[0][ch][code]*(1-t)+table.phase_deg[1][ch][code]*t;
  return phase(1,b)-phase(0,a);
}
function twoElementPowerDb(angle,frequencyHz,spacingM,relativeDeg,offsetDeg=0){
  if(![angle,frequencyHz,spacingM,relativeDeg,offsetDeg].every(Number.isFinite)||frequencyHz<=0||spacingM<=0||Math.abs(angle)>90)return null;
  // Same receive sign convention as phase_table.equivalent_angles:
  // 360*f*d/c*sin(theta) + RF(CH2-CH1) + offset = 360*n.
  const phase=(360*frequencyHz*spacingM/299792458*Math.sin(angle*Math.PI/180)+relativeDeg+offsetDeg)*Math.PI/180;
  return 10*Math.log10(Math.max(1e-15,Math.cos(phase/2)**2));
}
function beamPatternModel(s){
  const selected=$('beamPatternSource').value==='selected';
  const p=selected?s.phase_plan?.[s.selected_angle_index]:s.phase_state;
  if(!p)return {error:selected?'このモードの選択設定は未対応です。「取得中の位相設定」を選んでください。':'位相設定の切替中、または設定情報待ち。'};
  const ch1=selected?p.ch1_command_deg:p.ch1,ch2=selected?p.ch2_command_deg:p.ch2;
  const frequencyHz=s.frequency_mhz[s.selected_frequency_index]*1e6;
  const spacingM=s.settings?.spacing_m,offsetDeg=s.configuration?.offset_deg??0;
  const relativeDeg=beamRelativePhase(frequencyHz,ch1,ch2);
  if(relativeDeg===null||!Number.isFinite(spacingM)||spacingM<=0||!Number.isFinite(offsetDeg))return {error:'位相表またはアンテナ間隔の適用範囲外です。'};
  const tile=s.heat_tiles?.[s.selected_tile_index];
  const centerMhz=selected?(tile?(tile.low_mhz+tile.high_mhz)/2:null):p.center_mhz;
  const reported=selected?p.actual_relative_deg:p.relative_rf_deg;
  const expected=beamRelativePhase(centerMhz*1e6,ch1,ch2);
  const mismatch=expected===null||!Number.isFinite(reported)?Infinity:Math.abs(((expected-reported)%360+540)%360-180);
  if(mismatch>0.02)return {error:'サーバーの位相表と描画用位相表が一致しません。理想曲線を停止しています。'};
  const points=Array.from({length:721},(_,i)=>{const angle=-90+i/4;return {angle,db:twoElementPowerDb(angle,frequencyHz,spacingM,relativeDeg,offsetDeg)};});
  return {points,ch1,ch2,frequencyHz,spacingM,relativeDeg,offsetDeg,angle:p.angle_deg,selected,centerMhz,
    status:selected?'選択した方位の設定':s.status==='running'?'取得中の位相設定':'停止前の最終設定（現在の機器状態ではありません）'};
}
function drawBeamPattern(s,q){
  if($('beamPatternEnabled').checked===false){$('beamPatternInfo').textContent='理想ビームパターン：非表示';return '';}
  const model=beamPatternModel(s);
  if(model.error){$('beamPatternInfo').textContent='理想ビームパターン：'+model.error;return model.error;}
  q.strokeStyle='#8b3fc7';q.lineWidth=2.5;q.setLineDash([10,4,2,4]);q.beginPath();
  model.points.forEach(({angle,db},i)=>{const p=powerPolarPoint(angle,db-20);if(i)q.lineTo(p.x,p.y);else q.moveTo(p.x,p.y);});
  q.stroke();q.setLineDash([]);q.fillStyle='#8b3fc7';q.textAlign='center';
  for(let k=1;k<=5;k++)q.fillText(String(-55+11*k),400+250*k/5,322);
  q.fillText('右目盛り・紫：理想相対電力 [dB]（外周0、中心−55）',400,376);
  const relative=((model.relativeDeg%360)+540)%360-180;
  const otherBand=!model.selected&&s.scan_cursor?.tile_index!==undefined&&s.scan_cursor.tile_index!==s.selected_tile_index;
  const label=`${model.status} / 設定方位 ${angleLabel(model.angle)} / CH1 ${model.ch1.toFixed(1)}°・CH2 ${model.ch2.toFixed(1)}° / 計算 ${ (model.frequencyHz/1e6).toFixed(3)} MHz / 間隔 ${model.spacingM} m / 表からのRF位相差 ${relative.toFixed(2)}° / 補正 ${model.offsetDeg.toFixed(2)}°`;
  $('beamPatternInfo').textContent=label+(otherBand?`。現在は別帯域（中心 ${model.centerMhz.toFixed(1)} MHz）を取得中。紫は表示周波数での予測です。`:'');
  return label;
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
  q.fillStyle='#526b7c';q.fillText('左目盛り・青/橙：受信PSD [dB(ADC count²/Hz)]',400,355);
  const beamLabel=drawBeamPattern(s,q);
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
  c.setAttribute('aria-label',`${frequency} MHzの方位別受信PSD。上0度、左マイナス90度、右プラス90度。${valid.length}方位点。強いほど外側。理想パターン：${beamLabel||'非表示'}。`);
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
function tileRows(tile){
  if($('angleDisplay').value==='all')return tile.display_angles.flatMap((angles,index)=>angles.map(angle=>({angle,index}))).filter(r=>Number.isFinite(r.angle)).sort((a,b)=>a.angle-b.angle);
  return tile.angles.map((angle,index)=>({angle,index})).filter(r=>Number.isFinite(r.angle)).sort((a,b)=>a.angle-b.angle);
}
function frequencyEdges(s){
  if(s.heat_frequency_edges_mhz)return s.heat_frequency_edges_mhz;
  const f=s.heat_frequency_mhz,df=f.length>1?f[1]-f[0]:.05;
  return [...f.map(v=>v-df/2),f.at(-1)+df/2];
}
function frequencyLimits(s){
  const edges=frequencyEdges(s),los=(s.heat_tiles||[]).map(t=>t.lo_mhz).filter(Number.isFinite);
  if(Number.isFinite(s.scan_cursor?.lo_mhz))los.push(s.scan_cursor.lo_mhz);
  return [Math.min(edges[0],...los),Math.max(edges.at(-1),...los)];
}
function frequencyY(f,limits){return 20+220*(limits[1]-f)/(limits[1]-limits[0]);}
function drawHeat(s){
  const waterfall=s.mode==='fixed'&&$('view').value==='last'&&s.waterfall?.length;
  const heat=waterfall?s.waterfall:s.heat,c=$('heat'),q=c.getContext('2d'),rows=heat.length,cols=heat[0].length;
  const x0=85,y0=20,w=870,h=220,delta=$('view').value==='delta';
  q.clearRect(0,0,c.width,c.height);q.font='13px sans-serif';
  const key=JSON.stringify([s.output,s.position_id,s.total_frames,$('view').value,s.reference_label,heat]);
  if(heatKey!==key||!heatCanvas){
    heatKey=key;const off=document.createElement('canvas');off.width=waterfall?cols:rows;off.height=waterfall?rows:cols;const o=off.getContext('2d');
    for(let a=0;a<rows;a++)for(let f=0;f<cols;f++){o.fillStyle=heat[a][f]===null?'#cdd6df':color(heat[a][f],delta);o.fillRect(waterfall?f:a,waterfall?rows-1-a:cols-1-f,1,1);}
    heatCanvas=off;
  }
  q.imageSmoothingEnabled=false;q.fillStyle='#526b7c';
  if(waterfall){
    q.drawImage(heatCanvas,x0,y0,w,h);q.textAlign='center';
    for(let i=0;i<=4;i++){const fi=Math.round((cols-1)*i/4);q.fillText(s.frequency_mhz[fi].toFixed(2),x0+w*(fi+.5)/cols,262);}
    q.textAlign='right';q.fillText('最新',77,32);q.fillText('-'+(s.waterfall_times[rows-1]-s.waterfall_times[0]).toFixed(1)+'s',77,240);
    for(let i=1;i<rows;i++)if(s.waterfall_positions[i]!==s.waterfall_positions[i-1]){q.strokeStyle='white';q.beginPath();q.moveTo(x0,y0+h*(1-i/rows));q.lineTo(x0+w,y0+h*(1-i/rows));q.stroke();}
    q.textAlign='center';q.fillText('RF frequency [MHz]',520,298);$('scanFrequencyStatus').textContent='固定ビームの時間×周波数表示';
  }else{
    const edges=frequencyEdges(s),limits=frequencyLimits(s),selected=angleRows(s);
    const fallback={tile_index:0,first:0,last:cols,low_mhz:edges[0],high_mhz:edges.at(-1),angles:s.angles,display_angles:s.angles.map(a=>Number.isFinite(a)?[a]:[])};
    const tiles=s.heat_tiles?.length?s.heat_tiles:[fallback];
    const selectedBounds=selected.length?angleEdges(selected.map(r=>r.angle)):[-90,90];
    const bounds=s.mode==='wide'?[-90,90]:[selectedBounds[0],selectedBounds.at(-1)];
    const xFor=angle=>x0+w*(angle-bounds[0])/(bounds[1]-bounds[0]);
    const yFor=f=>frequencyY(f,limits);
    q.fillStyle='#f2f5f8';q.fillRect(x0,y0,w,h);
    for(const tile of tiles){
      const axis=s.heat_tiles?.length?tileRows(tile):selected;if(!axis.length)continue;
      const borders=angleEdges(axis.map(r=>r.angle)),top=yFor(tile.high_mhz),height=yFor(tile.low_mhz)-top;
      for(let i=0;i<axis.length;i++){
        const left=xFor(borders[i]),width=xFor(borders[i+1])-left;
        if(width>0)q.drawImage(heatCanvas,axis[i].index,cols-tile.last,1,tile.last-tile.first,left,top,width,height);
      }
    }
    q.fillStyle='#526b7c';q.textAlign='center';
    for(let i=0;i<=4;i++){const a=bounds[0]+(bounds[1]-bounds[0])*i/4;q.fillText(a.toFixed(1)+'°',x0+w*i/4,262);}
    q.textAlign='right';for(let i=0;i<=4;i++){const f=limits[0]+(limits[1]-limits[0])*i/4;q.fillText(f.toFixed(2),69,yFor(f)+4);}
    q.save();q.translate(13,130);q.rotate(-Math.PI/2);q.textAlign='center';q.fillText('RF frequency [MHz]',0,0);q.restore();
    const cursor=s.scan_cursor;
    if(cursor){
      const active=tiles.find(t=>t.tile_index===cursor.tile_index)||fallback;
      const activeRows=s.heat_tiles?.length?tileRows(active):selected;
      const top=yFor(active.high_mhz),bottom=yFor(active.low_mhz);
      q.strokeStyle=s.status==='running'?'#e67e16':'#8294a4';q.lineWidth=2;q.strokeRect(x0,top,w,bottom-top);
      for(const point of activeRows.filter(r=>r.index===cursor.angle_index)){
        const x=xFor(point.angle);q.lineWidth=3;q.beginPath();q.moveTo(x-7,281);q.lineTo(x,270);q.lineTo(x+7,281);q.stroke();
        q.save();q.setLineDash([3,4]);q.lineWidth=1;q.beginPath();q.moveTo(x,top);q.lineTo(x,bottom);q.stroke();q.restore();
      }
      if(Number.isFinite(cursor.lo_mhz)){
        const y=yFor(cursor.lo_mhz);q.lineWidth=3;q.beginPath();q.moveTo(75,y-6);q.lineTo(83,y);q.lineTo(75,y+6);q.stroke();
        q.save();q.setLineDash([6,5]);q.lineWidth=1;q.beginPath();q.moveTo(x0,y);q.lineTo(x0+w,y);q.stroke();q.restore();
      }
      q.textAlign='left';q.fillStyle='#9c510d';q.fillText(`${s.status==='running'?'取得中':'最終位置'} ${angleLabel(cursor.angle_deg)} / LO ${Number.isFinite(cursor.lo_mhz)?cursor.lo_mhz.toFixed(3):'—'} MHz / 帯域 ${cursor.tile_index+1}/${cursor.tile_count}`,x0,322);
      $('scanFrequencyStatus').textContent=`> LO ${Number.isFinite(cursor.lo_mhz)?cursor.lo_mhz.toFixed(3):'—'} MHz ／ 橙枠：観測 ${active.low_mhz.toFixed(2)}〜${active.high_mhz.toFixed(2)} MHz ／ ^：取得中の対応方位`;
    }else $('scanFrequencyStatus').textContent='LO・取得帯域の確認待ち';
    q.textAlign='center';q.fillStyle='#526b7c';q.fillText(s.mode==='wide'?'対応方位 [°]（各帯域の実測位相表から計算）':s.phase_plan?.length?'対応方位 [°]（実測位相表から計算）':'設定方位 [°]',520,298);
  }
  q.textAlign='left';
  $('heatLegend').textContent=(delta?'青 −15 dB ← 白 0 dB → 赤 +15 dB / 灰：比較データなし':'jet：青 −75 → 赤 −20 dB(ADC count²/Hz) / 灰：未取得')+(!waterfall?' / LO付近の帯域外の余白は未観測':'');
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
  const ai=s.selected_angle_index,fi=s.selected_frequency_index;$('angleSelect').max=s.angles.length-1;$('angleSelect').value=ai;
  $('phasePlanContext').textContent=s.mode==='wide'?`選択周波数の帯域 ${s.selected_tile_index+1}/${s.heat_tiles.length} の設定表。帯域ごとに設定数と対応方位が異なります。`:'';
  $('spectrumContext').textContent=s.mode==='wide'?'各帯域で、選択設定の代表方位に最も近い取得設定を使用します。全周波数で完全に同じ方位ではありません。':'';
  if(averageApplied!==s.average_count){averageApplied=s.average_count;$('averageCount').value=s.average_count??0;}
  const ap=s.average_progress;if(ap)$('averageProgress').textContent=s.average_count?`直近${s.average_count}回平均 / 全設定の取得数 ${ap.min}〜${ap.max}/${s.average_count}回 / 選択セル ${ap.selected}/${s.average_count}回 / 必要回数に到達 ${(100*ap.complete_fraction).toFixed(0)}%`:`累積平均 / 全設定の取得数 ${ap.min}〜${ap.max}回 / 選択セル ${ap.selected}回`; 
  renderFreshness(s);
  $('angleText').textContent=angleLabel(selectedAlias??s.angles[ai]);$('freqText').textContent=s.frequency_mhz[fi].toFixed(3)+' MHz';
  $('positionName').textContent=s.label+(s.moving?' / 移動中':'');$('power').textContent=s.last_frame?.power_db?.toFixed(2)??'—';$('frames').textContent=s.frames;
  $('age').textContent=s.last_frame?.unix_s?Math.max(0,Date.now()/1000-s.last_frame.unix_s).toFixed(1)+' s':'—';$('referenceName').textContent='比較基準：'+(s.reference_label||'未設定')+(s.reference_label&&s.reference_average_count!==undefined?' / '+(s.reference_average_count?s.reference_average_count+'回平均':'累積平均'):'');$('progress').value=s.progress;
  $('scanStatus').textContent=s.mode==='fixed'?`固定ビーム / 各取得 ${s.last_frame?.exposure_ms?.toFixed(2)??'—'} ms / 画面更新の設定 ${Number($('refresh').value)/1000}秒`:`周回 ${(s.progress*100).toFixed(1)}% / 完了 ${s.cycles}周 / この位置で取得済み ${(s.coverage*100).toFixed(1)}% / 前回1周 ${s.cycle_seconds?.toFixed(1)??'—'}秒 / ${s.mode==='pairs'?`単一BW・LO固定 / 両CH ${s.angles.length}組`:['angle','phase'].includes(s.mode)?'単一BW・LO固定 / CH1 0°固定':`全100 MHz / 両CH組合せ・${s.total_settings}設定/周 / ${s.heat_tiles?.length||13}帯域`}`;
  const selection=s.selection_summary;$('selectionSummary').textContent=selection?`${s.mode==='wide'?'選択周波数の帯域：':''}${selection.width_deg?selection.width_deg+'°幅の代表設定':'全設定'}：方位あり ${selection.angle_settings}組 ＋ 端方向 ${selection.endfire_settings||0}組 ＋ 方位解なし ${selection.no_angle_selected}組 ＝ ${selection.selected_settings}組/周（元 ${selection.original_settings}組）。角度は代表設定の計算値を表示。`:'';
  drawPhase(s);drawHeat(s);drawColorbar($('view').value==='delta');
  $('phasePlanPanel').hidden=!s.phase_plan?.length;
  const planKey=JSON.stringify(s.phase_plan||[]);
  if(planKey!==phasePlanKey){phasePlanKey=planKey;$('phasePlanBody').replaceChildren();for(const p of s.phase_plan||[]){const tr=document.createElement('tr');for(const value of [p.representative_bins?.map(b=>b.center_deg+'°').join(', ')||'—',p.ch1_command_deg.toFixed(1)+'°',p.ch2_command_deg.toFixed(1)+'°',p.actual_relative_deg.toFixed(2)+'°',angleLabel(p.angle_deg),(p.response_peak_angles_deg?.length?p.response_peak_angles_deg.join(', ')+' / 端方向のモデル最大・残差 '+p.endfire_residual_deg.toFixed(2)+'°':p.equivalent_angles_deg.length?p.equivalent_angles_deg.map(a=>a.toFixed(2)).join(', '):'±90°内に同相となる方位解なし')]){const td=document.createElement('td');td.textContent=value;tr.appendChild(td);}$('phasePlanBody').appendChild(tr);}}

  const nextPlotKey=JSON.stringify([s.output,s.position_id,s.total_frames,s.average_count,$('view').value,$('angleDisplay').value,ai,fi,s.reference_spectrum,s.reference_angle_response,s.phase_state,s.status,$('beamPatternEnabled').checked,$('beamPatternSource').value]);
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
for(const id of ['view','angleSelect','freqSelect','angleDisplay'])$(id).oninput=()=>{if(id==='angleSelect'||id==='angleDisplay'||id==='freqSelect')selectedAlias=null;poll();};
for(const id of ['beamPatternEnabled','beamPatternSource'])$(id).onchange=()=>{if(current)render(current);};
$('heat').onclick=e=>{
  if(!current?.angles)return;const r=e.target.getBoundingClientRect(),x=(e.clientX-r.left)*1000/r.width,y=(e.clientY-r.top)*340/r.height;
  if(x<85||x>955||y<20||y>240)return;
  const waterfall=current.mode==='fixed'&&$('view').value==='last';
  if(waterfall){$('freqSelect').value=Math.max(0,Math.min(current.frequency_mhz.length-1,Math.floor((x-85)/870*current.frequency_mhz.length)));poll();return;}
  const limits=frequencyLimits(current),frequency=limits[1]-(y-20)/220*(limits[1]-limits[0]);
  const tile=current.heat_tiles?.find(t=>frequency>=t.low_mhz&&frequency<=t.high_mhz);if(current.heat_tiles?.length&&!tile)return;
  const axis=tile?tileRows(tile):angleRows(current);if(!axis.length)return;
  const edges=angleEdges(axis.map(r=>r.angle)),bounds=current.mode==='wide'?[-90,90]:[edges[0],edges.at(-1)],angle=bounds[0]+(x-85)/870*(bounds[1]-bounds[0]);
  const row=axis.reduce((a,b)=>Math.abs(a.angle-angle)<=Math.abs(b.angle-angle)?a:b);
  $('angleSelect').max=tile?tile.angles.length-1:current.angles.length-1;$('angleSelect').value=row.index;selectedAlias=row.angle;
  let fi=0;for(let i=1;i<current.frequency_mhz.length;i++)if(Math.abs(current.frequency_mhz[i]-frequency)<Math.abs(current.frequency_mhz[fi]-frequency))fi=i;
  $('freqSelect').value=fi;poll();
};

$('refresh').onchange=()=>{displayPeriod=0;lastDisplayTime=0;poll();};
poll();
