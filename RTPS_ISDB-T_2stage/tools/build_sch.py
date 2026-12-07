import re, uuid, math, sys, design
SYMDIR="/usr/share/kicad/symbols/"
def U(): return str(uuid.uuid4())
def extract(lib, name):
    txt=open(SYMDIR+lib+".kicad_sym").read()
    i=txt.index(f'\n  (symbol "{name}"')+1; d=0
    for j in range(i,len(txt)):
        if txt[j]=='(': d+=1
        elif txt[j]==')':
            d-=1
            if d==0: return txt[i:j+1]
def pins_of(body):
    # returns {pin_number: (x,y,angle,unit)}
    res={}
    for m in re.finditer(r'\(symbol "[^"]*_(\d+)_(\d+)"',body):
        pass
    # iterate units by splitting
    for um in re.finditer(r'\(symbol "([^"]*?)_(\d+)_(\d+)"(.*?)(?=\n    \(symbol "|\Z)',body,re.S):
        unit=int(um.group(2))
        for pm in re.finditer(r'\(pin \w+ \w+ \(at ([-\d.]+) ([-\d.]+) (\d+)\).*?\(number "([^"]+)"',um.group(4),re.S):
            res[(pm.group(4),unit)]=(float(pm.group(1)),float(pm.group(2)),int(pm.group(3)))
    return res
LIBSYM={}
def libsym(lib_id):
    if lib_id in LIBSYM: return LIBSYM[lib_id]
    lib,name=lib_id.split(":")
    body=extract(lib,name)
    m=re.search(r'\(extends "([^"]+)"\)',body)
    if m: raise SystemExit("extends not supported: "+lib_id)
    body=body.replace(f'(symbol "{name}"',f'(symbol "{lib_id}"',1)
    LIBSYM[lib_id]=(body,pins_of(body)); return LIBSYM[lib_id]

ROOT=U(); PROJECT="RTPS_ISDB-T_2stage"
items=[]; sym_uuid={}
G=1.27
def snap(v): return round(v/G)*G
def place(p, lib_id, x, y, rot, unit=1, pinsel=None, show_val=True):
    body,pins=libsym(lib_id)
    uid=U(); sym_uuid.setdefault(p["ref"],uid)
    props=[("Reference",p["ref"]),("Value",p["value"]),("Footprint",p["fp"]),("Datasheet",""),("MPN",p["mpn"]),("Note",p["note"])]
    s=f'  (symbol (lib_id "{lib_id}") (at {x:.2f} {y:.2f} {rot}) (unit {unit})\n    (in_bom {"no" if p["ref"].startswith("H") else "yes"}) (on_board yes) (dnp no) (uuid {uid})\n'
    for k,(n,v) in enumerate(props):
        hide=" hide" if n not in ("Reference","Value") else ""
        dx,dy={0:(2.54,-1.27),1:(2.54,1.27)}.get(k,(0,0))
        if rot in (0,180): dx,dy=(dx,dy) if n in("Reference","Value") else (0,0)
        s+=f'    (property "{n}" "{v}" (at {x+dx:.2f} {y+dy:.2f} 0) (effects (font (size 1.016 1.016)) (justify left){hide}))\n'
    for (num,u),_ in pins.items():
        if u in (0,unit): s+=f'    (pin "{num}" (uuid {U()}))\n'
    s+=f'    (instances (project "{PROJECT}" (path "/{ROOT}" (reference "{p["ref"]}") (unit {unit}))))\n  )\n'
    items.append(s)
    # stubs + labels
    for (num,u),(px,py,pa) in pins.items():
        if u not in (0,unit): continue
        if pinsel and num not in pinsel: continue
        net=p["pins"].get(num)
        if net is None: continue
        r=math.radians(rot)
        # symbol coords (y up) -> rotate -> schematic (y down)
        rx=px*math.cos(r)-py*math.sin(r); ry=px*math.sin(r)+py*math.cos(r)
        ex,ey=x+rx,y-ry
        oa=math.radians(pa+rot+180)  # outward direction (symbol coords)
        ox,oy=math.cos(oa),-math.sin(oa)
        L=2.54
        sx,sy=snap(ex+ox*L),snap(ey+oy*L)
        items.append(f'  (wire (pts (xy {ex:.2f} {ey:.2f}) (xy {sx:.2f} {sy:.2f})) (stroke (width 0) (type default)) (uuid {U()}))\n')
        if net=="GND":
            ang=0
            gp={"ref":"#PWR","value":"GND"}
            items.append(power_gnd(sx,sy))
        else:
            ang={(1,0):0,(-1,0):180,(0,-1):90,(0,1):270}[(round(ox),round(oy))]
            just="left" if ang in (0,90) else "right"
            items.append(f'  (label "{net}" (at {sx:.2f} {sy:.2f} {ang}) (fields_autoplaced) (effects (font (size 1.016 1.016)) (justify {just})) (uuid {U()}))\n')
pwr_n=[0]
def power_gnd(x,y):
    libsym("power:GND"); pwr_n[0]+=1; ref=f"#PWR{pwr_n[0]:03d}"
    return (f'  (symbol (lib_id "power:GND") (at {x:.2f} {y:.2f} 0) (unit 1) (in_bom yes) (on_board yes) (dnp no) (uuid {U()})\n'
            f'    (property "Reference" "{ref}" (at {x:.2f} {y+6.35:.2f} 0) (effects (font (size 1.27 1.27)) hide))\n'
            f'    (property "Value" "GND" (at {x:.2f} {y+3.81:.2f} 0) (effects (font (size 1.016 1.016))))\n'
            f'    (property "Footprint" "" (at {x:.2f} {y:.2f} 0) (effects (font (size 1.27 1.27)) hide))\n'
            f'    (property "Datasheet" "" (at {x:.2f} {y:.2f} 0) (effects (font (size 1.27 1.27)) hide))\n'
            f'    (pin "1" (uuid {U()}))\n    (instances (project "{PROJECT}" (path "/{ROOT}" (reference "{ref}") (unit 1))))\n  )\n')

SC=5.08
def S(xp,yp): return snap(20+(xp-100)*8.5), snap(15+(yp-100)*6.3)
for p in design.parts:
    xp,yp,rot=p["pos"]; r=p["ref"]
    if r=="U1": continue
    lib_id=p["sym"]; x,y=S(xp,yp)
    if r in ("J1","J2"):
        srot=0 if r=="J1" else 180; x=snap(x+(10 if r=="J1" else -10))
    elif r.startswith("H"): continue
    elif r=="J3": srot=270; x,y=snap(120.0+30-100+ (0)),snap(x and 0)  # placed later
    else: srot=(int(rot)+90)%360
    if r=="J3": continue
    place(p,lib_id,x,y,srot)
up=[p for p in design.parts if p["ref"]=="U1"][0]
place(up,"Amplifier_Operational:LM2904",*S(117.0,129.0),0,unit=1)
place(up,"Amplifier_Operational:LM2904",*S(124.5,129.0),180,unit=2)
place(up,"Amplifier_Operational:LM2904",*S(120.5,124.5),0,unit=3)
j3=[p for p in design.parts if p["ref"]=="J3"][0]
place(j3,"Connector_Generic:Conn_01x05",*S(103.0,135.0),180)
for k,p in enumerate([p for p in design.parts if p["ref"].startswith("H")]):
    place(p,"Mechanical:MountingHole",snap(200+k*12.7),snap(278),0)
# notes
note=("RTPS (reflection-type phase shifter) x2, ISDB-T LO path.\\n"
      "Lumped branch-line 90deg hybrid + SMV1234 varactor + series L per reflective port.\\n"
      "All hybrid nodes share DC: one bias per stage via 10k (R1/R2). C1/C6/C11 = DC blocks.\\n"
      "Bias: CTRL 0-3.3V (DAC or PWM) -> LM358 gain 4 -> 0-13.2V (needs VB 15V; VB 12V -> ~10.5V max).\\n"
      "Tie CTRL1 and CTRL2 to one DAC for a single-knob 360deg shifter, or drive separately.\\n"
      "Band variants (L35/L50/Csh/Ls):  LOW 470-550MHz: 11n/16n/13p/22n (default)\\n"
      "  MID 548-626MHz: 8.7n/12n/12p/15n    HIGH 626-710MHz: 8.7n/12n/10p/18n")
items.append(f'  (text "{note}" (at 25.4 282 0) (effects (font (size 1.27 1.27)) (justify left bottom)) (uuid {U()}))\n')
out=['(kicad_sch (version 20230121) (generator eeschema)\n',f'  (uuid {ROOT})\n','  (paper "A3")\n',
     '  (title_block (title "RTPS 2-stage varactor phase shifter (ISDB-T LO)") (date "2026-12-07") (rev "0.1") (comment 1 "Default build: LOW band 470-550 MHz"))\n',
     '  (lib_symbols\n']+["    "+b.replace("\n","\n  ")+"\n" for b,_ in LIBSYM.values()]+['  )\n']+items+[
     '  (sheet_instances (path "/" (page "1")))\n)\n']
open(sys.argv[1],"w").write("".join(out))
import json; json.dump(sym_uuid,open(sys.argv[2],"w"))
print("ok", len(items))
