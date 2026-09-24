const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(__dirname+'/live_view.js','utf8').replace(/\npoll\(\);\s*$/,'\n');
const nodes=new Map(),points=[];
const drawing=new Proxy({}, {get:(t,k)=>t[k]||((...args)=>{
  if(k==='lineTo'&&t.strokeStyle==='#8b3fc7')points.push(args);
}),set:(t,k,v)=>(t[k]=v,true)});
function node(id){if(!nodes.has(id))nodes.set(id,{value:'0',width:800,height:380,textContent:'',getContext:()=>drawing,setAttribute:()=>{},replaceChildren:()=>{},appendChild:()=>{}});return nodes.get(id);}
node('view').value='mean';node('angleDisplay').value='all';node('refresh').value='100';
node('beamPatternEnabled').checked=true;node('beamPatternSource').value='current';
const fixture=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const context=vm.createContext({document:{getElementById:node,createElement:()=>node('new')},TOKEN:'test',fixture});
vm.runInContext(source,context);
const run=code=>vm.runInContext(code,context);
function close(actual,expected,tolerance=1e-10){assert(Math.abs(actual-expected)<tolerance,`${actual} != ${expected}`);}
// Analytic reference cases: broadside, half-power, steered null, grating lobes.
run('var f=2.45e9,d=299792458/f/2;');
close(run('twoElementPowerDb(0,f,d,0)'),0);
close(run('twoElementPowerDb(30,f,d,0)'),10*Math.log10(.5));
assert(run('twoElementPowerDb(90,f,d,0)') < -140);
close(run('twoElementPowerDb(30,f,d,-90)'),0);
assert(run('twoElementPowerDb(-30,f,d,-90)') < -140);
close(run('twoElementPowerDb(30,f,d,-70,-20)'),0);
for(const angle of [-90,0,90])close(run(`twoElementPowerDb(${angle},f,d*2,0)`),0);
close(run('twoElementPowerDb(90,f,d*.8,180)'),10*Math.log10(Math.cos(Math.PI/10)**2));
assert(run('twoElementPowerDb(0,f,d*.8,180)') < -140);
assert.equal(run('twoElementPowerDb(91,f,d,0)'),null);
assert.equal(run('beamRelativePhase(2.3e9,0,0)'),null);
assert.equal(run('beamRelativePhase(f,10,0)'),null);
close(run('beamRelativePhase(f,337.5,337.5)'),run('(BEAM_PHASE_TABLE.phase_deg[0][1][15]+BEAM_PHASE_TABLE.phase_deg[1][1][15]-BEAM_PHASE_TABLE.phase_deg[0][0][15]-BEAM_PHASE_TABLE.phase_deg[1][0][15])/2'));
// Use a known acknowledged pair so this test is independent of capture timing.
run(`fixture.phase_state={ch1:0,ch2:0,relative_rf_deg:0,center_mhz:2404,angle_deg:0};fixture.status='running';`);
run('render(fixture)');
assert.match(node('beamPatternInfo').textContent,/取得中の位相設定/);
assert(points.length===720&&points.every(p=>p.every(Number.isFinite)));
assert.match(node('beamPatternInfo').textContent,new RegExp(fixture.frequency_mhz[fixture.selected_frequency_index].toFixed(3)));
// Phase changes must repaint before the next IQ frame increments total_frames.
run('fixture.phase_state.ch2=90;fixture.phase_state.relative_rf_deg=beamRelativePhase(2.404e9,0,90);render(fixture)');
assert.match(node('beamPatternInfo').textContent,/CH1 0.0°・CH2 90.0°/);
run('fixture.status="stopped";render(fixture)');
assert.match(node('beamPatternInfo').textContent,/停止前の最終設定/);
run('fixture.status="running";');
run('fixture.phase_state=null;render(fixture)');
assert.match(node('beamPatternInfo').textContent,/切替中/);
node('beamPatternSource').value='selected';
run('render(fixture)');
assert.match(node('beamPatternInfo').textContent,/選択した方位の設定/);
const model=run('beamPatternModel(fixture)');assert(!model.error);assert.equal(model.points.length,721);
close(model.points[0].angle,-90);close(model.points.at(-1).angle,90);
// No data / delta view still shows theory without changing the measured series.
run('fixture.angle_response.fill(null);fixture.reference_angle_response=null;');
node('view').value='delta';run('render(fixture)');
assert.match(node('powerPolarNote').textContent,/データ待ち/);
assert.match(node('beamPatternInfo').textContent,/選択した方位/);
run('fixture.phase_plan[fixture.selected_angle_index].actual_relative_deg+=10;plotKey="";render(fixture)');
assert.match(node('beamPatternInfo').textContent,/一致しません/);
node('beamPatternEnabled').checked=false;run('render(fixture)');
assert.match(node('beamPatternInfo').textContent,/非表示/);
if(process.argv[3]){
  node('beamPatternEnabled').checked=true;
  for(let ti=0;ti<13;ti++){
    context.fixture=JSON.parse(fs.readFileSync(process.argv[3]+`/fixture_${String(ti).padStart(2,'0')}.json`));
    for(let ai=0;ai<context.fixture.phase_plan.length;ai++){
      context.fixture.selected_angle_index=ai;
      const result=run('beamPatternModel(fixture)');
      assert(!result.error,`band ${ti}, setting ${ai}: ${result.error}`);
      assert(result.points.every(p=>Number.isFinite(p.db)&&p.db<=1e-10));
      // Endfire states retain their coherent loss instead of being renormalized.
      if(context.fixture.phase_plan[ai].angle_kind==='endfire_array_factor_maximum')
        assert(Math.max(...result.points.map(p=>p.db))<=0);
    }
  }
}
console.log('Two-element physics, phase interpolation, current/selected overlays, live phase tracking, missing data and calibration guard passed.');
