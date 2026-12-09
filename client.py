"""Small SDK for a mobile app backend running a bounded, read-only recovery review."""
import argparse
import json
import os
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Keep the credential bound to its configured origin.
        return None


class Client:
    def __init__(self, endpoint, token):
        origin = urlsplit(endpoint)
        local = origin.scheme == "http" and origin.hostname in {"localhost","127.0.0.1","::1"}
        if not (local or origin.scheme == "https") or not origin.hostname or origin.username or origin.password or origin.query or origin.fragment:
            raise ValueError("Configure an HTTPS endpoint or local loopback address")
        if not isinstance(token, str) or not token or any(ord(c)<33 or ord(c)>126 for c in token):
            raise ValueError("A valid server-bound credential is required")
        self.endpoint = endpoint.rstrip("/")
        self._token = token
        self._http = build_opener(NoRedirect())

    def ask(self, prompt):
        request = Request(self.endpoint+"/v1/ask", data=json.dumps({"prompt":prompt}).encode(),
                          headers={"Content-Type":"application/json","Authorization":"Bearer "+self._token})
        try:
            with self._http.open(request,timeout=15) as response:
                data=json.loads(response.read(65536))
        except HTTPError as exc:
            raise RuntimeError(f"Factory returned HTTP {exc.code}") from None
        if not isinstance(data,dict) or not isinstance(data.get("answer"),str) or not isinstance(data.get("citations"),list):
            raise ValueError("Unexpected response format")
        return data


def recovery_review(client, service, owner_service, *, max_calls=2):
    """Collect a cited duration and duty owner. Complete only after both evidence checks."""
    if not all(isinstance(s,str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9-]{0,31}",s) for s in (service,owner_service)):
        raise ValueError("A service identifier must be one word")
    if type(max_calls) is not int or max_calls not in {1,2}:
        raise ValueError("Select a budget of one or two calls")
    goals=[
        ("duration", f"What is the {service} recovery window?", service),
        ("owner", f"Who owns {owner_service}?",owner_service),
    ]
    steps=[]
    for name,prompt,anchor in goals[:max_calls]:
        result=client.ask(prompt)
        cited=anchor.lower() in result["citations"]
        if name=="duration":
            valid=bool(re.search(r"\b[0-9]+ (?:hours?|minutes?|days?)\b", result["answer"]))
        else:
            valid=len(set(result["citations"]))>=2 and "graph" in result.get("trace",[])
        ok=cited and valid and not result.get("blocked")
        steps.append({"goal":name,"input":prompt,"answer":result["answer"],"sources":result["citations"],"passed":ok})
        if not ok:
            return {"status":"needs_review","reason":f"missing {name} evidence","steps":steps}
    return {"status":"complete" if len(steps)==2 else "budget_exhausted","steps":steps}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url",default="http://127.0.0.1:8180")
    p.add_argument("--service",default="Atlas")
    p.add_argument("--owner-service",default="Orion")
    args=p.parse_args()
    result=recovery_review(Client(args.url,os.getenv("FACTORY_API_TOKEN")),args.service,args.owner_service)
    print(json.dumps(result,indent=2))
    return int(result["status"]!="complete")


if __name__=="__main__":
    raise SystemExit(main())
