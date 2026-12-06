"""Probe how USD maps a tick-timed layer (10 time codes per second) into stages with other rates.

Run with Isaac Sim's Python and its USD libraries (docs/stage-8.md, 확인 1):
    tools\\isaac_python.ps1 tools\\usd_timing_probe.py
"""

from pxr import Sdf, Usd

DATA = """#usda 1.0
(
    timeCodesPerSecond = 10
    startTimeCode = 0
    endTimeCode = 50
)
def Xform "W"
{
    double3 xformOp:translate.timeSamples = {
        0: (0, 0, 0),
        50: (5, 0, 0),
    }
    uniform token[] xformOpOrder = ["xformOp:translate"]
}
"""

data = Sdf.Layer.CreateAnonymous("ticks.usda")
data.ImportFromString(DATA)
direct = Usd.Stage.Open(data)
attr = direct.GetPrimAtPath("/W").GetAttribute("xformOp:translate")
print("direct: tcps", direct.GetTimeCodesPerSecond(), "| tc 10 ->", attr.Get(10), "| tc 23 ->", attr.Get(23))

root = Sdf.Layer.CreateAnonymous("root30.usda")
root.timeCodesPerSecond = 30
root.startTimeCode, root.endTimeCode = 0, 150
root.subLayerPaths.append(data.identifier)
wrapped = Usd.Stage.Open(root)
attr = wrapped.GetPrimAtPath("/W").GetAttribute("xformOp:translate")
print("wrapped in 30 tcps: tcps", wrapped.GetTimeCodesPerSecond(), "| tc 30 (1.0 s) ->", attr.Get(30),
      "| tc 69 (2.3 s) ->", attr.Get(69), "| samples", attr.GetTimeSamples())
