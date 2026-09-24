const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const nodes=new Map();
function node(id){if(!nodes.has(id))nodes.set(id,{value:'mean',textContent:'',replaceChildren:()=>{},appendChild:()=>{}});return nodes.get(id);}
const context=vm.createContext({document:{getElementById:node,createElement:()=>({textContent:'',appendChild:()=>{}})},TOKEN:'test'});
vm.runInContext(fs.readFileSync(__dirname+'/live_view.js','utf8').replace(/\npoll\(\);\s*$/,'\n'),context);
const range={oldest_unix_s:100,newest_unix_s:120,span_seconds:20,newest_age_seconds:5,oldest_last_age_seconds:10};
context.s={mode:'wide',status:'running',moving:false,average_count:5,average_progress:{complete_fraction:0},
 scan_timing:{total_settings:489,completed_settings:0,last_complete_seconds:null,estimated_cycle_seconds:null,estimate_source:'waiting',active:true,remaining_seconds:null,average_ready_eta_seconds:null},
 freshness:{server_unix_s:125,selected_display:null,position_average:null,bands:[{tile_index:0,low_mhz:2400,high_mhz:2408,received_settings:0,total_settings:36,latest:null,average:null,average_min:0,average_max:0,ready_settings:0}]}};
const draw=()=>vm.runInContext('freshnessKey="";renderFreshness(s)',context);
draw();assert.equal(node('measuredCycle').textContent,'未完了');assert.equal(node('remainingScan').textContent,'推定待ち');assert.match(node('selectedTimeRange').textContent,/未取得/);
Object.assign(context.s.scan_timing,{estimated_cycle_seconds:240,remaining_seconds:220,average_ready_eta_seconds:1200,estimate_source:'partial_first_cycle'});
Object.assign(context.s.freshness,{selected_display:range,position_average:range});
Object.assign(context.s.freshness.bands[0],{latest:range,average:range});
draw();assert.equal(node('estimatedCycle').textContent,'4分00秒');assert.equal(node('remainingScan').textContent,'3分40秒');assert.match(node('timingContext').textContent,/初回/);assert.match(node('selectedTimeRange').textContent,/幅 20.0秒/);
context.s.scan_timing.last_complete_seconds=242;context.s.scan_timing.estimate_source='completed_cycles';context.s.scan_timing.estimate_overrun=true;
draw();assert.equal(node('measuredCycle').textContent,'4分02秒');assert.equal(node('remainingScan').textContent,'見込み時間を超過');
context.s.moving=true;draw();assert.equal(node('averageReadyEta').textContent,'平均一時停止');
context.s.moving=false;context.s.scan_timing.active=false;draw();assert.equal(node('remainingScan').textContent,'停止中');assert.equal(node('averageReadyEta').textContent,'停止中');
context.s.average_count=0;draw();assert.equal(node('averageReadyEta').textContent,'累積平均');
context.s.average_count=5;context.s.average_progress.complete_fraction=1;draw();assert.equal(node('averageReadyEta').textContent,'到達済み');
console.log('Freshness UI states passed: initial, estimated, measured, missing, overrun, moving, stopped, cumulative, ready.');
