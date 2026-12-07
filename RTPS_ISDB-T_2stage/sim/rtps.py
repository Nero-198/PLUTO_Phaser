"""Lumped-element reflection-type phase shifter (RTPS) simulator (nodal analysis)."""
import numpy as np

# SMV1234 C-V table (Skyworks SMV123x datasheet, Table 4), pF
SMV1234_V = np.array([0,.5,1,1.5,2,2.5,3,3.5,4,4.5,5,5.5,6,6.5,7,7.5,8,9,10,11,12,13,14,15])
SMV1234_C = np.array([9.63,7.53,6.28,5.39,4.68,4.09,3.58,3.15,2.81,2.54,2.32,2.15,2.02,1.90,1.80,1.72,1.65,1.55,1.47,1.42,1.38,1.35,1.33,1.32])
def c_smv1234(v):
    return np.interp(v, SMV1234_V, SMV1234_C)*1e-12

Z0 = 50.0
class Circuit:
    def __init__(self):
        self.el = []   # (n1, n2, yfunc)
        self.nodes = {'0':0}
        self.ports = []  # node names
    def n(self, name):
        if name not in self.nodes: self.nodes[name] = len(self.nodes)
        return self.nodes[name]
    def add(self, a, b, yf):
        self.el.append((self.n(a), self.n(b), yf))
    # element helpers ---------------------------------------------------
    def R(self,a,b,r): self.add(a,b,lambda w: 1/r)
    def L(self,a,b,l,Q=40, f_q=600e6, cp=0.0):
        if l==0:
            self.add(a,b,lambda w:1e6); return
        def y(w):
            rs = 2*np.pi*f_q*l/Q*np.sqrt(w/(2*np.pi*f_q))  # skin-effect-ish
            return 1/(rs+1j*w*l) + 1j*w*cp
        self.add(a,b,y)
    def C(self,a,b,c,esr=0.15,esl=0.35e-9):
        self.add(a,b,lambda w: 1/(esr+1j*w*esl+1/(1j*w*c)))
    def VAR(self,a,b,c,rs=0.8,ls=0.7e-9):
        self.add(a,b,lambda w: 1/(rs+1j*w*ls+1/(1j*w*c)))
    def port(self,a): self.ports.append(self.n(a))
    def s(self, f):
        f = np.atleast_1d(f); N=len(self.nodes); P=len(self.ports)
        S = np.zeros((len(f),P,P),complex)
        for k,fk in enumerate(f):
            w=2*np.pi*fk; Y=np.zeros((N,N),complex)
            for a,b,yf in self.el:
                y=yf(w); Y[a,a]+=y; Y[b,b]+=y; Y[a,b]-=y; Y[b,a]-=y
            for p in self.ports: Y[p,p]+=1/Z0
            Yr=Y[1:,1:]
            # excite each port with Norton source 2/Z0 (1V incident)
            for j,pj in enumerate(self.ports):
                I=np.zeros(N-1,complex); I[pj-1]=2/Z0  # V source 2V through Z0
                V=np.linalg.solve(Yr,I)
                for i,pi in enumerate(self.ports):
                    S[k,i,j]= V[pi-1] - (1.0 if i==j else 0.0)
        return S

def add_stage(c, pfx, nin, nout, v, p):
    """one RTPS stage between nodes nin and nout (DC-blocked externally).
    p: dict of component values"""
    A,B,C_,D = pfx+'A',pfx+'B',pfx+'C',pfx+'D'
    c.L(nin and A or A, B, p['L35'], Q=p['QL'])
    c.L(C_, D, p['L35'], Q=p['QL'])
    c.L(A, D, p['L50'], Q=p['QL'])
    c.L(B, C_, p['L50'], Q=p['QL'])
    for nd in (A,B,C_,D):
        c.C(nd,'0',p['Csh'])
        c.C(nd,'0',p['Cpad'],esr=1e-3,esl=0)
    for nd in (B,C_):
        c.L(nd, nd+'v', p['Ls'], Q=p['QLs'])
        c.VAR(nd+'v','0', c_smv1234(v) if p.get('cfun') is None else p['cfun'](v))
        c.C(nd+'v','0',p.get('Cvpar',0.3e-12),esr=1e-3,esl=0)
    c.R(D,'0',10e3)  # bias resistor (AC grounded far end)
    return A, D

DEFAULT = dict(L35=9.1e-9, L50=13e-9, Csh=12e-12, Cpad=0.3e-12, Ls=8.2e-9, QL=45, QLs=45, Cb=100e-12)

def one_stage(v, p=DEFAULT):
    c=Circuit()
    c.C('in','A0',p['Cb']); c.port('in')
    A,D=add_stage(c,'s1',None,None,v,p)
    c.add('A0',A,lambda w:1e6)  # short
    c.C(D,'out',p['Cb']); c.port('out')
    return c

def two_stage(v1, v2, p=DEFAULT):
    c=Circuit()
    c.C('in','s1A',p['Cb']); c.port('in')
    add_stage(c,'s1',None,None,v1,p)
    c.C('s1D','s2A',p['Cb'])
    add_stage(c,'s2',None,None,v2,p)
    c.C('s2D','out',p['Cb']); c.port('out')
    return c
