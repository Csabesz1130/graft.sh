"use strict";
const $=id=>document.getElementById(id);
const money=n=>"$"+(n/100).toFixed(2);
let index=0, report;
const notes=[
  "The first request fails a required account check. No funds are reserved.",
  "The eligible refund is confirmed. The reviewer can now close that obligation.",
  "The other agent shares the same cap. The second refund remains open for review."
];
$("advance").onclick=async()=>{
  $("advance").disabled=true;
  try {
    if(!report) {
      const fixture=await (await fetch("/packs")).json();
      const response=await fetch("/simulate",{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({scenario:"billing",source:JSON.stringify(fixture.billing.policy)})});
      if(!response.ok) throw Error();
      report=await response.json();
    }
    if(index===3){index=0;$("items").replaceChildren();}
    const row=report.transactions[index];
    const label=document.createElement("div"),badge=document.createElement("span");
    badge.className="badge"+(row.status==="DENIED"?" deny":""); badge.textContent=row.status;
    label.append("Request "+(index+1)+" · "+money(row.amount),badge);$("items").append(label);
    $("balance").textContent=money(report.policy.limit-row.used)+" remaining";
    $("bar").value=row.used;
    $("note").textContent=notes[index++];
    $("advance").textContent=index===3?"Replay decisions":"Next decision";
  }catch{ $("note").textContent="Simulation unavailable. Check the local signing dependency."; }
  finally{$("advance").disabled=false;}
};
