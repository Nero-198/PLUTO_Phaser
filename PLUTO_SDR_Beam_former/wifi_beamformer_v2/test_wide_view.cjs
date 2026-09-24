const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
const source=fs.readFileSync(__dirname+'/live_view.js','utf8').replace(/\npoll\(\);\s*$/,'\n');
const nodes=new Map(),images=[],lines=[];
const drawing=new Proxy({}, {get:(t,k)=>t[k]||((...args)=>{
  if(k==='drawImage')images.push(args);
  if(k==='lineTo')lines.push(args);
}),set:(t,k,v)=>(t[k]=v,true)});
function node(id){if(!nodes.has(id))nodes.set(id,{value:'0',width:1000,height:340,textContent:'',getContext:()=>drawing,setAttribute:()=>{},replaceChildren:()=>{},appendChild:()=>{}});return nodes.get(id);}
node('view').value='last';node('angleDisplay').value='all';node('refresh').value='100';
const context=vm.createContext({document:{getElementById:node,createElement:()=>node('new')},TOKEN:'test'});
vm.runInContext(source,context);
for(let ti=0;ti<13;ti++){
  const fixture=JSON.parse(fs.readFileSync(process.argv[2]+`/fixture_${String(ti).padStart(2,'0')}.json`));
  context.fixture=fixture;
  for(const display of ['all','principal']){
    node('angleDisplay').value=display;images.length=0;lines.length=0;
    vm.runInContext('plotKey="";render(fixture)',context);
    assert.equal(Number(node('angleSelect').max),fixture.angles.length-1);
    assert.match(node('phasePlanContext').textContent,new RegExp(`${ti+1}/13`));
    assert.match(node('scanFrequencyStatus').textContent,new RegExp(fixture.scan_cursor.lo_mhz.toFixed(3)));
    const yy=vm.runInContext('frequencyY(fixture.scan_cursor.lo_mhz,frequencyLimits(fixture))',context);
    assert(yy>=20&&yy<=240);
    assert(lines.some(([x,y])=>x===83&&Math.abs(y-yy)<1e-9),'LO chevron uses actual LO, not RF center');
    if(ti===0)assert.equal(yy,240);
    for(const args of images){
      assert(args.slice(1).every(Number.isFinite));
      assert(args[1]>=0&&args[1]<fixture.heat.length);
      assert(args[2]>=0&&args[2]+args[4]<=fixture.heat[0].length);
      assert(args[3]>0&&args[4]>0&&args[7]>0&&args[8]>0);
    }
    assert(images.length>400,'All frequency tiles, not just the selected tile, are drawn');
  }
}
console.log('13-band rendering, local angle axes, variable row counts and LO chevrons passed.');
