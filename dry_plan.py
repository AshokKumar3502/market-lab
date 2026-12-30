# Trial branch only: can GitHub open the filing? Sends nothing.
import runpy, sys
from hosting import news as N
L = "https://nsearchives.nseindia.in/corporate/"
print("NAUKRI mild:", N.mild({"link": L + "NAUKRI2_29122026001107_IEILReg30_Cyber_Attack.pdf"}), "| ASTRON mild:", N.mild({"link": L + "ASTRON_29122026133002_Intimation.pdf"}))
N.check()
