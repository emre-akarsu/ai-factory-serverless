"""Validate the calculator behind the deployed estimator entirely in this process."""
import argparse
import json
from pathlib import Path
from factory.actions import mcp_rpc


def run():
    rows=[]
    for name,minutes,rate,ok,text in (
        ("Ninety minutes",90,"0.20",True,"USD 0.30"),
        ("No active minutes",0,"9.99",True,"USD 0.00"),
        ("Half-cent rounding",1,"0.30",True,"USD 0.01"),
        ("Negative duration",-1,"0.20",False,"minutes must be an integer between 0 and 999999")
    ):
        args={"minutes":minutes,"usd_per_hour":rate}
        result=mcp_rpc({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"estimate_compute","arguments":args}})["result"]
        actual={"ok":not result.get("isError",False),"text":result["content"][0]["text"]}
        expected={"ok":ok,"text":text}
        rows.append({"name":name,"input":args,"expected":expected,"actual":actual,"passed":actual==expected})
    return rows


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=Path("results")); args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=True)
    rows=run()
    (args.output/"estimator-local.json").write_text(json.dumps({"cases":rows},indent=2)+"\n")
    print("Estimator local:",sum(r["passed"] for r in rows),"/",len(rows))
    raise SystemExit(int(not all(r["passed"] for r in rows)))
