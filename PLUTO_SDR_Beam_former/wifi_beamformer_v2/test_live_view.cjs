// Standalone Node check of plotting geometry and full rendering with API data.
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const source = fs.readFileSync(__dirname+'/live_view.js','utf8').replace(/\npoll\(\);\s*$/, '\n');
const fixture = JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
const elements = new Map();
const context2d = new Proxy({}, {get: (t,k) => t[k] || (() => {}), set: (t,k,v) => (t[k]=v,true)});
function element(id) {
  if(!elements.has(id)) elements.set(id,{value:'0',width:1000,height:340,textContent:'',
    getContext:()=>context2d,setAttribute:()=>{},replaceChildren:()=>{},appendChild:()=>{}});
  return elements.get(id);
}
element('view').value='mean';element('angleDisplay').value='all';element('refresh').value='100';
const context = vm.createContext({document:{getElementById:element,createElement:()=>element('new')},TOKEN:'test',fixture});
vm.runInContext(source,context);
const evalJS = code => vm.runInContext(code,context);
assert.equal(evalJS('powerPolarPoint(0,null)'),null);
assert.equal(evalJS('powerPolarPoint(91,-30)'),null);
assert.equal(evalJS('powerPolarPoint(-91,-30)'),null);
assert.equal(evalJS('powerPolarPoint(0,-20).x'),400);
assert.equal(evalJS('powerPolarPoint(0,-20).y'),50);
assert.equal(evalJS('powerPolarPoint(-90,-20).x'),150);
assert.equal(evalJS('powerPolarPoint(90,-20).x'),650);
assert.equal(evalJS('powerPolarPoint(0,-100).y'),300);
assert.equal(evalJS('powerPolarPoint(0,0).y'),50);
assert.equal(evalJS('JSON.stringify(angleEdges([-90,0,90]))'),'[-90,-45,45,90]');
for(const view of ['last','mean','delta']) {
  element('view').value=view;
  for(const display of ['all','principal']) {
    element('angleDisplay').value=display;
    evalJS('plotKey="";render(fixture)');
    assert.match(element('powerPolarInfo').textContent,/34\/34/);
    assert.match(element('phaseAliases').textContent,/端方向/);
  }
}
evalJS('fixture.angle_response.fill(null);fixture.reference_angle_response=null;plotKey="";render(fixture)');
assert.match(element('powerPolarNote').textContent,/データ待ち/);
console.log('Polar geometry and render checks passed (last/mean/delta, aliases, endfire, missing data).');
