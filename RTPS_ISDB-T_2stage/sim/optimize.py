import numpy as np, rtps, itertools, json
Ls_list=[12e-9,15e-9,18e-9,22e-9]
Lser=np.array([6.8,7.5,8.2,8.7,9.1,10,11,12,13,15,16,18,20,22,24,27])*1e-9
Cser=np.array([8.2,9.1,10,11,12,13,15,16,18,20,22])*1e-12
CPAD=0.45e-12   # estimated layout parasitic per hybrid node (pads+trace over 0.1mm prepreg)
V=np.linspace(0.3,10.5,28)
bands={'LOW':(470e6,550e6),'MID':(548e6,626e6),'HIGH':(626e6,710e6)}
def near(arr,x,n=2):
    i=np.argsort(abs(arr-x))[:n]; return arr[i]
res={}
for name,(fa,fb) in bands.items():
    f0=np.sqrt(fa*fb); w=2*np.pi*f0
    fs=np.linspace(fa,fb,7)
    best=None
    for L35,L50,Cs in itertools.product(near(Lser,35.36/w,4),near(Lser,50/w,4),near(Cser,1/(w*35.36)+1/(w*50)-CPAD,4)):
        p=dict(rtps.DEFAULT,L35=L35,L50=L50,Csh=Cs,Cpad=CPAD)
        # S11 at mid-bias only for screening
        S=np.array([rtps.one_stage(v,p).s(fs) for v in (0.3,3,10.5)])
        s11=20*np.log10(abs(S[:,:,0,0])).max()
        if best is None or s11<best[0]: best=(s11,L35,L50,Cs)
    s11,L35,L50,Cs=best
    out=[]
    for Ls in Ls_list:
        p=dict(rtps.DEFAULT,L35=L35,L50=L50,Csh=Cs,Cpad=CPAD,Ls=Ls)
        S=np.array([rtps.one_stage(v,p).s(fs) for v in V])
        s21=S[:,:,1,0]; ph=np.unwrap(np.angle(s21),axis=0)
        rng=np.degrees(ph.max(0)-ph.min(0)); il=-20*np.log10(abs(s21))
        out.append((Ls,rng.min(),il.max(),20*np.log10(abs(S[:,:,0,0])).max()))
        print(name,f"L35={L35*1e9:.1f} L50={L50*1e9:.1f} Csh={Cs*1e12:.1f} Ls={Ls*1e9:.0f}: min range/stage={rng.min():.0f}°  IL max={il.max():.1f}dB  S11 worst={20*np.log10(abs(S[:,:,0,0])).max():.1f}")
