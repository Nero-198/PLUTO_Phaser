"""Single source of truth for the RTPS board: parts, nets, footprints, placement."""
FP_L   = "Inductor_SMD:L_0603_1608Metric_Pad1.05x0.95mm_HandSolder"
FP_C   = "Capacitor_SMD:C_0402_1005Metric_Pad0.74x0.62mm_HandSolder"
FP_C06 = "Capacitor_SMD:C_0603_1608Metric_Pad1.08x0.95mm_HandSolder"
FP_C08 = "Capacitor_SMD:C_0805_2012Metric_Pad1.18x1.45mm_HandSolder"
FP_R   = "Resistor_SMD:R_0603_1608Metric_Pad0.98x0.95mm_HandSolder"
FP_D   = "Diode_SMD:D_SOD-523"
FP_SMA = "Connector_Coaxial:SMA_Samtec_SMA-J-P-X-ST-EM1_EdgeMount"
FP_U   = "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm"
FP_J3  = "Connector_PinHeader_2.54mm:PinHeader_1x05_P2.54mm_Vertical"
FP_JP  = "Jumper:SolderJumper-2_P1.3mm_Open_RoundedPad1.0x1.5mm"
FP_H   = "MountingHole:MountingHole_3.2mm_M3"

# Default build = LOW band variant (470-550 MHz, ISDB-T ch13-25). See VARIANTS.
VARIANTS = {
  "LOW":  dict(band="470-550 MHz (ch13-25)",  L35="11nH", L50="16nH", CSH="13pF",  LS="22nH"),
  "MID":  dict(band="548-626 MHz (ch26-38)",  L35="8.7nH", L50="12nH", CSH="12pF", LS="18nH"),
  "HIGH": dict(band="626-710 MHz (ch39-52)",  L35="9.1nH", L50="13nH", CSH="9.1pF", LS="18nH"),
}
V = VARIANTS["LOW"]

MPN = {
  "11nH": "Sunlord SDWL1608C11NJSTF (alt Murata LQW18AN11NG00D)",
  "16nH": "Sunlord SDWL1608C16NJSTF (alt Murata LQW18AN16NG00D)",
  "22nH": "Sunlord SDWL1608C22NJSTF LCSC C316381 (alt Murata LQW18AN22NG00D)",
  "13pF": "0402 C0G 50V 13pF +/-2% (e.g. Murata GRM1555C1H130GA01D)",
  "100pF":"0402 C0G 50V 100pF (e.g. Murata GRM1555C1H101JA01D)",
  "SMV1234":"Skyworks SMV1234-079LF (SC-79) - Digikey/Mouser",
}

parts = []  # dict(ref, sym, value, fp, pins{pin:net}, pos(x,y,rot), mpn, note)
def P(ref, sym, value, fp, pins, pos=None, mpn="", note=""):
    parts.append(dict(ref=ref, sym=sym, value=value, fp=fp, pins=pins, pos=pos, mpn=mpn, note=note))

# ---------------- RF chain ----------------
Y0 = 110.0
P("J1","Connector:Conn_Coaxial","RF_IN (LO in)",FP_SMA,{"1":"RFIN","2":"GND"},(100.0,Y0,None),"Edge-mount SMA jack, 1.6mm PCB (Samtec SMA-J-P-H-ST-EM1 or generic)")
P("C1","Device:C_Small","100pF",FP_C,{"1":"RFIN","2":"S1_A"},(108.6,Y0,0),"0402 C0G 100pF","DC block")

def stage(n, x0, lref, cref, dref, rref):
    s=f"S{n}_"; A,B,C,D=(x0,Y0),(x0,Y0+5),(x0+5,Y0+5),(x0+5,Y0)
    nets=dict(A=s+"A",B=s+"B",C=s+"C",D=s+"D",BV=s+"BV",CV=s+"CV")
    L=[f"L{lref+i}" for i in range(6)]; Cs=[f"C{cref+i}" for i in range(4)]
    P(L[0],"Device:L_Small",V["L35"],FP_L,{"1":nets["A"],"2":nets["B"]},(x0,Y0+2.5,-90),"0603 wirewound","hybrid 35.4ohm arm")
    P(L[1],"Device:L_Small",V["L50"],FP_L,{"1":nets["A"],"2":nets["D"]},(x0+2.5,Y0,0),"0603 wirewound","hybrid 50ohm arm")
    P(L[2],"Device:L_Small",V["L50"],FP_L,{"1":nets["B"],"2":nets["C"]},(x0+2.5,Y0+5,0),"0603 wirewound","hybrid 50ohm arm")
    P(L[3],"Device:L_Small",V["L35"],FP_L,{"1":nets["D"],"2":nets["C"]},(x0+5,Y0+2.5,-90),"0603 wirewound","hybrid 35.4ohm arm")
    P(L[4],"Device:L_Small",V["LS"],FP_L,{"1":nets["B"],"2":nets["BV"]},(x0,Y0+7.5,-90),"0603 wirewound","varactor series L (range extension)")
    P(L[5],"Device:L_Small",V["LS"],FP_L,{"1":nets["C"],"2":nets["CV"]},(x0+5,Y0+7.5,-90),"0603 wirewound","varactor series L (range extension)")
    P(Cs[0],"Device:C_Small",V["CSH"],FP_C,{"1":nets["A"],"2":"GND"},(x0,Y0-1.7,90),"0402 C0G 2%","hybrid shunt C")
    P(Cs[1],"Device:C_Small",V["CSH"],FP_C,{"1":nets["B"],"2":"GND"},(x0-1.6,Y0+5,180),"0402 C0G 2%","hybrid shunt C")
    P(Cs[2],"Device:C_Small",V["CSH"],FP_C,{"1":nets["C"],"2":"GND"},(x0+6.6,Y0+5,0),"0402 C0G 2%","hybrid shunt C")
    P(Cs[3],"Device:C_Small",V["CSH"],FP_C,{"1":nets["D"],"2":"GND"},(x0+5,Y0-1.7,90),"0402 C0G 2%","hybrid shunt C")
    P(f"D{dref}","Device:D_Capacitance","SMV1234-079LF",FP_D,{"1":nets["BV"],"2":"GND"},(x0,Y0+11.0,-90),"Skyworks SMV1234-079LF","varactor, cathode to RF")
    P(f"D{dref+1}","Device:D_Capacitance","SMV1234-079LF",FP_D,{"1":nets["CV"],"2":"GND"},(x0+5,Y0+11.0,-90),"Skyworks SMV1234-079LF","varactor, cathode to RF")
    P(f"R{rref}","Device:R_Small","10k",FP_R,{"1":f"BIAS{n}","2":nets["BV"]},(x0-2.5,Y0+9.4,0),"0603 1%","bias feed (all hybrid nodes share DC)")
    return nets

stage(1,112.0,1,2,1,1)
P("C6","Device:C_Small","100pF",FP_C,{"1":"S1_D","2":"S2_A"},(120.0,Y0,0),"0402 C0G 100pF","inter-stage DC block")
stage(2,123.0,7,7,3,2)
P("C11","Device:C_Small","100pF",FP_C,{"1":"S2_D","2":"RFOUT"},(131.4,Y0,0),"0402 C0G 100pF","DC block")
P("J2","Connector:Conn_Coaxial","RF_OUT (LO out)",FP_SMA,{"1":"RFOUT","2":"GND"},(140.0,Y0,None),"Edge-mount SMA jack, 1.6mm PCB")

# ---------------- bias drivers (LM358, gain 4: 0-3.3V -> 0-13.2V) ----------------
UX,UY=120.0,128.8
P("U1","Amplifier_Operational:LM2904","LM358",FP_U,
  {"1":"OUTA","2":"INA_N","3":"INA_P","4":"GND","5":"INB_P","6":"INB_N","7":"OUTB","8":"VB"},(UX,UY,0),"LM358DR (SOIC-8), any LM358/LM2904","dual op-amp, supply VB=12-16V")
for ch,sg,n in (("A",-1,1),("B",1,2)):
    ctrl=f"CTRL{n}"; inp=f"IN{ch}_P"; inn=f"IN{ch}_N"; out=f"OUT{ch}"; bias=f"BIAS{n}"
    base = {"A":3,"B":8}[ch]; cb={"A":12,"B":14}[ch]
    X=lambda dx: UX+sg*dx
    P(f"R{base}","Device:R_Small","10k",FP_R,{"1":ctrl,"2":inp},(X(7.5),UY+3.2,0 if ch=="A" else 180),"0603 1%","PWM/DAC RC filter")
    P(f"C{cb}","Device:C_Small","1uF",FP_C,{"1":inp,"2":"GND"},(X(3.9),133.0,-90),"0402 X5R 16V","RC filter (fc=16Hz)")
    P(f"R{base+1}","Device:R_Small","100k",FP_R,{"1":ctrl,"2":"GND"},(X(10.8),UY+3.2,90),"0603 1%","pull-down (input open -> 0V)")
    P(f"R{base+2}","Device:R_Small","30k",FP_R,{"1":out,"2":inn},(X(6.0),UY-0.6,-90),"0603 1%","gain set Rf")
    P(f"R{base+3}","Device:R_Small","10k",FP_R,{"1":inn,"2":"GND"},(X(8.6),UY-0.6,90),"0603 1%","gain set Rg (G=1+Rf/Rg=4)")
    P(f"R{base+4}","Device:R_Small","1k",FP_R,{"1":out,"2":bias},(X(6.0),UY-4.4,90),"0603 1%","op-amp isolation")
    P(f"C{cb+1}","Device:C_Small","100nF",FP_C,{"1":bias,"2":"GND"},({"A":109.6,"B":120.6}[ch],121.5,0),"0402 X7R","bias decoupling")
P("C16","Device:C_Small","100nF",FP_C,{"1":"VB","2":"GND"},(UX+2.0,UY-4.0,0),"0402 X7R 25V","VB decoupling")
P("C17","Device:C_Small","10uF",FP_C08,{"1":"VB","2":"GND"},(UX-2.0,UY-4.2,0),"0805 X5R 25V","VB bulk")
P("J3","Connector_Generic:Conn_01x05","CTRL",FP_J3,{"1":"CTRL1","2":"GND","3":"VB","4":"GND","5":"CTRL2"},(UX-5.08,136.2,90),"2.54mm 1x5 pin header","1:CTRL1 2:GND 3:VB(12-16V) 4:GND 5:CTRL2")
for i,(x,y) in enumerate([(103.6,102.3),(136.4,102.3),(103.6,134.6),(136.4,134.6)],1):
    P(f"H{i}","Mechanical:MountingHole","M3",FP_H,{},(x,y,0),"","")
BOARD=(100.0,100.0,140.0,138.0)
