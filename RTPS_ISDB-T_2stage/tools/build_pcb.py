import sys, math, pcbnew, design
from pcbnew import VECTOR2I, FromMM, ToMM
LIB="/usr/share/kicad/footprints/"
board=pcbnew.BOARD()
board.SetCopperLayerCount(4)
ds=board.GetDesignSettings()
ds.SetBoardThickness(FromMM(1.6))
ds.m_TrackMinWidth=FromMM(0.15); ds.m_MinClearance=FromMM(0.15)
ds.m_ViasMinSize=FromMM(0.5); ds.m_MinThroughDrill=FromMM(0.3); ds.m_HoleClearance=FromMM(0.25)
ds.m_CopperEdgeClearance=FromMM(0.3)

nets={}
def net(name):
    if name not in nets:
        ni=pcbnew.NETINFO_ITEM(board,name); board.Add(ni); nets[name]=ni
    return nets[name]

import json
SYMU=json.load(open(sys.argv[2])) if len(sys.argv)>2 else {}
fps={}
for p in design.parts:
    lib,name=p["fp"].split(":")
    fp=pcbnew.FootprintLoad(LIB+lib+".pretty",name)
    fp.SetReference(p["ref"]); fp.SetValue(p["value"])
    board.Add(fp)
    x,y,rot=p["pos"]
    if p["ref"]=="J1": rot=-90   # connector body outward to the left
    if p["ref"]=="J2": rot=90
    fp.SetOrientationDegrees(rot)
    fp.SetPosition(VECTOR2I(FromMM(x),FromMM(y)))
    for pad in fp.Pads():
        n=p["pins"].get(pad.GetNumber())
        if n: pad.SetNet(net(n))
    fps[p["ref"]]=fp
    if SYMU.get(p["ref"]):
        fp.SetPath(pcbnew.KIID_PATH("/"+SYMU[p["ref"]]))
    r=fp.Reference(); r.SetTextSize(VECTOR2I(FromMM(0.8),FromMM(0.8))); r.SetTextThickness(FromMM(0.12))
# Fix connector so that its PCB-edge reference line (local y=+2.1) lands on board edge
x0,y0,x1,y1=design.BOARD
for ref,edge in (("J1",x0),("J2",x1)):
    fp=fps[ref]; pad1=[q for q in fp.Pads() if q.GetNumber()=="1"][0]
    # local edge at y=+2.1 ; after rotation it's along x. Move so edge coincides
    c=fp.GetPosition(); a=math.radians(fp.GetOrientationDegrees())
    ex = ToMM(c.x) + 2.1*math.sin(a)   # rotated local (0,2.1)
    fp.SetPosition(VECTOR2I(c.x+FromMM(edge-ex),c.y))

def padpos(ref,num):
    for q in fps[ref].Pads():
        if q.GetNumber()==num: p=q.GetPosition(); return (ToMM(p.x),ToMM(p.y))
def track(pts,netname,w,layer=pcbnew.F_Cu):
    for a,b in zip(pts[:-1],pts[1:]):
        t=pcbnew.PCB_TRACK(board); t.SetStart(VECTOR2I(FromMM(a[0]),FromMM(a[1])))
        t.SetEnd(VECTOR2I(FromMM(b[0]),FromMM(b[1]))); t.SetWidth(FromMM(w)); t.SetLayer(layer)
        t.SetNet(net(netname)); t.SetLocked(True); board.Add(t)
_vias=[]
def via(x,y,netname="GND",d=0.6,drill=0.3):
    if any(abs(x-a)<0.7 and abs(y-c)<0.7 for a,c in _vias): return
    _vias.append((x,y))
    v=pcbnew.PCB_VIA(board); v.SetPosition(VECTOR2I(FromMM(x),FromMM(y)))
    v.SetWidth(FromMM(d)); v.SetDrill(FromMM(drill)); v.SetNet(net(netname)); v.SetLocked(True); board.Add(v)

W50=0.18   # 50 ohm microstrip on 0.0994mm prepreg (same as PE44820B-X board)
WN=0.3     # inside lumped hybrid (electrically tiny)
Y0=design.Y0
# ---- RF routing ----
track([padpos("J1","1"),padpos("C1","1")],"RFIN",W50)
def stage_route(n,x0,Cin,Cout,Ls):
    s=f"S{n}_"; A=(x0,Y0);D=(x0+5,Y0);B=(x0,Y0+5);C=(x0+5,Y0+5)
    for node,netn in ((A,s+"A"),(B,s+"B"),(C,s+"C"),(D,s+"D")):
        for fp in fps.values():
            for q in fp.Pads():
                if q.GetNetname()==netn:
                    pp=(ToMM(q.GetPosition().x),ToMM(q.GetPosition().y))
                    if abs(pp[0]-node[0])<0.01 or abs(pp[1]-node[1])<0.01:
                        track([node,pp],netn,WN)
                    else:
                        track([node,(pp[0],node[1]),pp] if abs(pp[1]-node[1])<abs(pp[0]-node[0]) else [node,(node[0],pp[1]),pp],netn,WN)
    for col,netn in ((x0,s+"BV"),(x0+5,s+"CV")):
        pts=[]
        for fp in fps.values():
            for q in fp.Pads():
                if q.GetNetname()==netn: pts.append((ToMM(q.GetPosition().x),ToMM(q.GetPosition().y)))
        nd=(col,Y0+9.4)
        for pp in pts: track([nd,pp],netn,WN)
stage_route(1,112.0,"C1","C6",None)
stage_route(2,123.0,"C6","C11",None)
track([padpos("C11","2"),padpos("J2","1")],"RFOUT",W50)

# ---- GND vias next to every GND pad in the RF area + all small parts ----
for ref,fp in fps.items():
    if ref.startswith(("J1","J2","H","J3")): continue
    for q in fp.Pads():
        if q.GetNetname()!="GND": continue
        px,py=ToMM(q.GetPosition().x),ToMM(q.GetPosition().y)
        c=fp.GetPosition(); cx,cy=ToMM(c.x),ToMM(c.y)
        dx,dy=px-cx,py-cy; L=math.hypot(dx,dy) or 1
        off=0.85 if ref.startswith(("D","C")) else 0.95
        if ref=="U1": continue
        if ref=="C17": off=1.35
        via(px+dx/L*off, py+dy/L*off)
# SMA ground pads: vias
for ref in ("J1","J2"):
    for q in fps[ref].Pads():
        if q.GetNetname()=="GND" and q.IsOnLayer(pcbnew.F_Cu):
            px,py=ToMM(q.GetPosition().x),ToMM(q.GetPosition().y)
            for k in (-1.2,0,1.2):
                via(px+k,py)
# ---- bias / DC routing (F.Cu, 0.3 mm) ----
WD=0.3
R=[("OUTA",[(117.525,126.895),(114.0,126.895)]),("OUTA",[(114.0,125.312),(114.0,127.287)]),
   ("INA_N",[(117.525,128.165),(115.0,128.165),(115.0,129.113),(114.0,129.113),(111.4,129.113)]),
   ("INA_P",[(117.525,129.435),(116.1,129.435),(116.1,132.43)]),("INA_P",[(116.1,132.0),(113.412,132.0)]),
   ("CTRL1",[(114.92,136.2),(114.92,134.6),(109.2,134.6),(109.2,132.912)]),("CTRL1",[(111.588,134.6),(111.588,132.0)]),
   ("VB",[(120.0,136.2),(120.0,125.9),(116.963,125.9),(116.963,124.6)]),("VB",[(120.0,125.9),(121.433,125.9)]),
   ("VB",[(122.475,126.895),(121.433,126.895),(121.433,124.8)]),
   ("OUTB",[(122.475,128.165),(124.6,128.165),(124.6,127.287),(126.0,127.287)]),("OUTB",[(126.0,125.312),(126.0,127.287)]),
   ("INB_N",[(122.475,129.435),(126.0,129.435)]),("INB_N",[(126.0,129.113),(128.6,129.113)]),
   ("INB_P",[(122.475,130.705),(123.9,130.705),(123.9,132.43)]),("INB_P",[(123.9,132.0),(126.588,132.0)]),
   ("CTRL2",[(125.08,136.2),(125.08,134.6),(130.8,134.6),(130.8,132.912)]),("CTRL2",[(128.412,134.6),(128.412,132.0)]),
   ("BIAS1",[(114.0,123.487),(108.588,123.487),(108.588,119.4)]),
   ("BIAS2",[(126.0,123.487),(119.588,123.487),(119.588,119.4)]),
   ("GND",[(117.525,130.705),(119.0,130.705)]),
]
for n,pts in R: track(pts,n,WD)
via(119.0,130.705)
# stitching vias along the 50 ohm lines (grounded coplanar fence)
for xa,xb in ((104.6,107.4),(132.6,136.0)):
    x=xa
    while x<=xb+1e-6:
        via(x,Y0-0.9); via(x,Y0+0.9); x+=1.4
# board perimeter stitching
x=101.2
while x<139:
    for y in (y0+0.8,y1-0.8):
        if not (99<x<108 and y>130) and not (132<x<141 and y>130) and not (x<107 and y<107) and not (x>133 and y<107) and not (111<x<129 and y>130):
            via(x,y)
    x+=2.5

# ---- outline ----
for a,b in (((x0,y0),(x1,y0)),((x1,y0),(x1,y1)),((x1,y1),(x0,y1)),((x0,y1),(x0,y0))):
    s=pcbnew.PCB_SHAPE(board); s.SetShape(pcbnew.SHAPE_T_SEGMENT); s.SetLayer(pcbnew.Edge_Cuts)
    s.SetStart(VECTOR2I(FromMM(a[0]),FromMM(a[1]))); s.SetEnd(VECTOR2I(FromMM(b[0]),FromMM(b[1]))); s.SetWidth(FromMM(0.1)); board.Add(s)

def rect_poly(xa,ya,xb,yb):
    pts=pcbnew.VECTOR_VECTOR2I()
    for x,y in ((xa,ya),(xb,ya),(xb,yb),(xa,yb)): pts.append(VECTOR2I(FromMM(x),FromMM(y)))
    return pts
# GND zones on all 4 layers
for i,layer in enumerate((pcbnew.F_Cu,pcbnew.In1_Cu,pcbnew.In2_Cu,pcbnew.B_Cu)):
    z=pcbnew.ZONE(board); z.SetLayer(layer); z.SetNet(net("GND"))
    z.AddPolygon(rect_poly(x0+0.2,y0+0.2,x1-0.2,y1-0.2))
    z.SetLocalClearance(FromMM(0.3 if layer==pcbnew.F_Cu else 0.25)); z.SetMinThickness(FromMM(0.2))
    z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL if layer!=pcbnew.F_Cu else pcbnew.ZONE_CONNECTION_THERMAL)
    z.SetThermalReliefGap(FromMM(0.3)); z.SetThermalReliefSpokeWidth(FromMM(0.3))
    z.SetAssignedPriority(0); z.SetZoneName(f"GND_{i}")
    board.Add(z)
# keep-out on In1 under SMA centre pins (reduce pad capacitance)
for ref in ("J1","J2"):
    q=[q for q in fps[ref].Pads() if q.GetNumber()=="1"][0]; bb=q.GetBoundingBox()
    z=pcbnew.ZONE(board); z.SetIsRuleArea(True); z.SetDoNotAllowCopperPour(True)
    z.SetDoNotAllowTracks(False); z.SetDoNotAllowVias(False); z.SetDoNotAllowPads(False); z.SetDoNotAllowFootprints(False)
    z.SetLayer(pcbnew.In1_Cu)
    z.AddPolygon(rect_poly(ToMM(bb.GetLeft())-0.3,ToMM(bb.GetTop())-0.3,ToMM(bb.GetRight())+0.3,ToMM(bb.GetBottom())+0.3))
    board.Add(z)

# In1 GND cut-out under the lumped hybrids + varactor loads: removes ~2 pF/node of pad
# capacitance to the 0.1 mm-away In1 plane (reference becomes In2, 1.36 mm away).
z=pcbnew.ZONE(board); z.SetIsRuleArea(True); z.SetDoNotAllowCopperPour(True)
z.SetDoNotAllowTracks(False); z.SetDoNotAllowVias(False); z.SetDoNotAllowPads(False); z.SetDoNotAllowFootprints(False)
z.SetLayer(pcbnew.In1_Cu); z.AddPolygon(rect_poly(109.4,109.0,130.6,122.3)); z.SetZoneName("HYBRID_CUTOUT_In1"); board.Add(z)
# netclass for bias tracks
ds.m_NetSettings.m_DefaultNetClass.SetTrackWidth(FromMM(0.3))
ds.m_NetSettings.m_DefaultNetClass.SetClearance(FromMM(0.2))
ds.m_NetSettings.m_DefaultNetClass.SetViaDiameter(FromMM(0.6))
ds.m_NetSettings.m_DefaultNetClass.SetViaDrill(FromMM(0.3))

# silk labels
def text(s,x,y,size=1.0,layer=pcbnew.F_SilkS):
    t=pcbnew.PCB_TEXT(board); t.SetText(s); t.SetPosition(VECTOR2I(FromMM(x),FromMM(y)))
    t.SetTextSize(VECTOR2I(FromMM(size),FromMM(size))); t.SetTextThickness(FromMM(0.15)); t.SetLayer(layer); board.Add(t)
text("RTPS 2-stage  ISDB-T LO phase shifter",120,101.6,0.9)
text("IN",103.0,114.8,1.0); text("OUT",137.0,114.8,1.0)
t=pcbnew.PCB_TEXT(board); t.SetText("CTRL1 GND VB(12-16V) GND CTRL2"); t.SetPosition(VECTOR2I(FromMM(120),FromMM(134.0)))
t.SetTextSize(VECTOR2I(FromMM(0.8),FromMM(0.8))); t.SetTextThickness(FromMM(0.12)); t.SetLayer(pcbnew.B_SilkS); t.SetMirrored(True); board.Add(t)
board.Save(sys.argv[1])
print("saved")
