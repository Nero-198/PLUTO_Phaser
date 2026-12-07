import numpy as np, rtps, matplotlib; matplotlib.use("Agg"); import matplotlib.pyplot as plt, json, sys
CPAD=0.45e-12
VAR={"LOW":dict(L35=11e-9,L50=16e-9,Csh=13e-12,Ls=22e-9,band=(470e6,550e6)),
     "MID":dict(L35=8.7e-9,L50=12e-9,Csh=12e-12,Ls=15e-9,band=(548e6,626e6)),
     "HIGH":dict(L35=8.7e-9,L50=12e-9,Csh=10e-12,Ls=18e-9,band=(626e6,710e6))}
V=np.linspace(0.0,13.0,53)
summary={}
outdir=sys.argv[1]
for name,v in VAR.items():
    p=dict(rtps.DEFAULT,L35=v["L35"],L50=v["L50"],Csh=v["Csh"],Ls=v["Ls"],Cpad=CPAD)
    fa,fb=v["band"]; fs=np.linspace(fa,fb,9)
    S=np.array([rtps.two_stage(x,x,p).s(fs) for x in V])  # both stages same bias
    s21=S[:,:,1,0]; ph=np.degrees(np.unwrap(np.angle(s21),axis=0)); ph-=ph[0]
    il=-20*np.log10(abs(s21)); s11=20*np.log10(abs(S[:,:,0,0])); s22=20*np.log10(abs(S[:,:,1,1]))
    rng=ph.max(0)-ph.min(0)
    S1=np.array([rtps.one_stage(x,p).s(fs) for x in V]); ph1=np.degrees(np.unwrap(np.angle(S1[:,:,1,0]),axis=0)); r1=ph1.max(0)-ph1.min(0)
    # bias range needed for 360 deg (two stages, common bias)
    vneed=[]
    for k in range(len(fs)):
        a=abs(ph[:,k]); idx=np.where(a>=360)[0]; vneed.append(float(V[idx[0]]) if len(idx) else None)
    # tolerance Monte-Carlo (L +/-5%, C +/-2%, varactor C +/-8%)
    rng_mc=[]; rs=np.random.default_rng(1)
    for _ in range(40):
        q=dict(p); q["L35"]*=1+rs.uniform(-.05,.05); q["L50"]*=1+rs.uniform(-.05,.05); q["Csh"]*=1+rs.uniform(-.02,.02); q["Ls"]*=1+rs.uniform(-.05,.05)
        cf=1+rs.uniform(-.08,.08); q["cfun"]=lambda x,cf=cf: rtps.c_smv1234(x)*cf
        SS=np.array([rtps.two_stage(x,x,q).s(fs[[0,4,8]]) for x in V[::4]])
        pp=np.degrees(np.unwrap(np.angle(SS[:,:,1,0]),axis=0)); rng_mc.append((pp.max(0)-pp.min(0)).min())
    summary[name]=dict(band_MHz=[fa/1e6,fb/1e6],range_2stage_deg_min=round(float(rng.min()),1),range_1stage_deg_min=round(float(r1.min()),1),
        IL_dB_min=round(float(il.min()),2),IL_dB_max=round(float(il.max()),2),IL_var_dB_worst=round(float((il.max(0)-il.min(0)).max()),2),
        S11_dB_worst=round(float(s11.max()),1),S22_dB_worst=round(float(s22.max()),1),
        Vbias_for_360deg=[None if x is None else round(x,2) for x in vneed],MC_range_min_deg=round(float(min(rng_mc)),1))
    fig,ax=plt.subplots(1,3,figsize=(15,4.3))
    for k in (0,4,8):
        ax[0].plot(V,-ph[:,k],label=f"{fs[k]/1e6:.0f} MHz"); ax[1].plot(V,-il[:,k]); ax[2].plot(V,s11[:,k])
    ax[0].axhline(360,color='k',lw=.6,ls='--'); ax[0].set(xlabel="Bias V (both stages)",ylabel="Phase delay rel. 0V [deg]",title=f"{name}: 2-stage phase shift"); ax[0].legend()
    ax[1].set(xlabel="Bias V",ylabel="S21 [dB]",title="Insertion loss"); ax[2].set(xlabel="Bias V",ylabel="S11 [dB]",title="Input match")
    for a in ax: a.grid(alpha=.3)
    fig.tight_layout(); fig.savefig(f"{outdir}/sim_{name}.png",dpi=110); plt.close(fig)
json.dump(summary,open(f"{outdir}/sim_summary.json","w"),indent=1)
print(json.dumps(summary,indent=1))
