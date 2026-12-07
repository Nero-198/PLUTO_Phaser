import re,sys,design,pcbnew
txt=open(sys.argv[1]).read()
sch={}
for m in re.finditer(r'\(net \(code "\d+"\) \(name "([^"]+)"\)(.*?)\)\s*\)\s*(?=\(net |\)\s*\)\s*$)',txt,re.S):
    pass
for blk in re.split(r'\n\s*\(net ',txt)[1:]:
    name=re.search(r'\(name "([^"]+)"\)',blk).group(1).lstrip("/")
    nodes=set(re.findall(r'\(node \(ref "([^"]+)"\) \(pin "([^"]+)"\)',blk))
    sch[name]=nodes
# design
des={}
for p in design.parts:
    for pin,n in p["pins"].items(): des.setdefault(n,set()).add((p["ref"],pin))
# pcb
b=pcbnew.LoadBoard(sys.argv[2]); pcb={}
for fp in b.GetFootprints():
    for q in fp.Pads():
        if q.GetNetname(): pcb.setdefault(q.GetNetname(),set()).add((fp.GetReference(),q.GetNumber()))
def norm(d): return {frozenset(v) for v in d.values() if not all(r.startswith("#") for r,_ in v)}
S={frozenset((r,p) for r,p in v if not r.startswith("#")) for v in sch.values()}
S={s for s in S if len(s)>0}
D=norm(des); P=norm(pcb)
print("sch vs design identical:",S==D, " pcb vs design identical:",P==D)
for x in S-D: print(" sch only:",sorted(x))
for x in D-S: print(" des only:",sorted(x))
