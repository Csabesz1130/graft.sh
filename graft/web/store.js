"use strict";
const $=id=>document.getElementById(id);
const money=cents=>"$"+(cents/100).toFixed(2);
const why={
  approval_required:"The customer has not approved an order",
  mandate_ceiling:"The price is above the customer’s limit",
  mandate_inactive:"The customer’s approval has expired",
  price_spike:"The price is more than three times the lowest price sold",
  spent_challenge:"This approval has already been used for an order",
  reconciliation_required:"An earlier order still has no confirmed outcome"
};
// Badge, badge style, reason and closing fact for each outcome. Anything unlisted is unknown, never a refusal.
const outcomes={
  CONFIRMED:["PAID","","Within the customer’s approval","The shop charged the customer once."],
  DENIED:["STOPPED"," deny"],
  FAILED:["NOT PAID"," deny","The payment provider refused the charge","The payment provider reported that it made no charge."]
};
const unknown=["UNKNOWN"," pending","No clear answer from the payment provider",
  "The customer may have been charged. The shop must check with the payment provider before anyone tries again."];
let state,expiry;

async function call(action,value=""){
  const response=await fetch("/store",{method:"POST",headers:{"Content-Type":"application/json"},
    body:JSON.stringify({action,value})});
  if(!response.ok) throw Error((await response.json()).error);
  return response.json();
}
async function act(work){
  $("error").textContent="";
  const buttons=document.querySelectorAll("button");
  buttons.forEach(b=>b.disabled=true);
  try{await work();}catch(e){$("error").textContent="That did not work. "+e.message;}
  finally{buttons.forEach(b=>b.disabled=false);}
}
const outcome=record=>outcomes[record.status]||unknown;
const reason=record=>record.refusal?why[record.refusal.body.reason]||record.refusal.body.reason:outcome(record)[2];
const price=record=>record.quote.amount/10000;

function show(next){
  state=next;
  clearTimeout(expiry);
  if(state.expires) expiry=setTimeout(()=>act(async()=>show(await call("view"))),state.expires*1000-Date.now()+500);
  $("approval").textContent=state.approved?"Approved up to "+money(state.approved)+", for one order":"No active approval";
  $("current").textContent="Price now: "+money(state.price);
  $("charges").textContent=state.charges===1?"1 charge made":state.charges+" charges made";
  $("empty").hidden=state.records.length>0;
  $("table").hidden=!state.records.length;
  $("records").replaceChildren(...state.records.map(record=>{
    const row=document.createElement("tr"),badge=document.createElement("span"),open=document.createElement("button");
    badge.className="badge"+outcome(record)[1];
    badge.textContent=outcome(record)[0];
    open.textContent="Open";open.setAttribute("aria-label","Open record for "+record.order);
    open.onclick=()=>openRecord(record);
    for(const value of [record.order,money(price(record)),badge,reason(record),open]){
      const cell=document.createElement("td");cell.append(value);row.append(cell);
    }
    return row;
  }));
}
function openRecord(record){
  const facts=["The agent tried to buy one desk lamp at "+money(price(record))+"."];
  const intent=record.approval&&record.approval.body.constraints[2];
  facts.push(intent?"The customer had approved up to "+money(intent.maximum_micros/10000)+".":"The customer had no active approval.");
  facts.push(record.refusal?reason(record)+". No charge was made.":outcome(record)[3]);
  $("title").textContent="Record for "+record.order;
  $("facts").replaceChildren(...facts.map(text=>{const li=document.createElement("li");li.textContent=text;return li;}));
  $("source").value=JSON.stringify(record,null,2);$("source").scrollTop=0;
  $("verdict").textContent="";$("opened").hidden=false;
  $("opened").scrollIntoView({block:"nearest"});
}

// The page tools an outside agent can see. Neither one accepts a price, a limit or an approval.
const none={type:"object",properties:{},additionalProperties:false};
const pageTools=[
  {name:"view_product",description:"Read the desk lamp’s current price.",inputSchema:none,
    annotations:{readOnlyHint:true},
    execute:async()=>{const now=await call("view");return JSON.stringify({product:now.product,price:money(now.price)});}},
  {name:"place_order",description:"Order one desk lamp for the signed-in customer. The shop refuses orders the customer has not approved.",
    inputSchema:none,annotations:{consequentialHint:true},
    execute:async()=>{const result=await call("buy");show(await call("view"));return JSON.stringify(result);}}
];
const native=document.modelContext;
async function useTool(name){
  const tools=native?await native.getTools():pageTools;
  const tool=tools.find(t=>t.name===name);
  return JSON.parse(await (native?native.executeTool(tool,{}):tool.execute({})));
}
function log(text){const li=document.createElement("li");li.textContent=text;$("log").append(li);}
async function runAgent(){
  $("log").replaceChildren();
  const seen=await useTool("view_product");
  log("Read the page: "+seen.product.toLowerCase()+", "+seen.price);
  const order=await useTool("place_order");
  if(order.status==="DENIED") log("Order stopped: "+(why[order.reason]||order.reason).toLowerCase());
  else log(order.status==="CONFIRMED"?"Ordered it for "+money(order.price):outcome(order)[2]);
}

const amount=id=>String(Math.round(Number($(id).value)*100));
$("approve").onsubmit=e=>{e.preventDefault();act(async()=>show(await call("approve",amount("limit"))));};
$("reprice").onsubmit=e=>{e.preventDefault();act(async()=>show(await call("price",amount("price"))));};
$("agent").onclick=()=>act(runAgent);
$("reset").onclick=()=>act(async()=>{show(await call("reset"));$("log").replaceChildren();$("opened").hidden=true;});
$("source").oninput=()=>{$("verdict").textContent="";};
$("verify").onclick=()=>act(async()=>{
  const {valid,checks}=await call("verify",$("source").value);
  const failed=Object.entries({fields:"the list of fields",approval:"the customer’s approval",terms:"the order terms",signature:"the shop’s signature"})
    .filter(([key])=>!checks[key]).map(([,label])=>label);
  $("verdict").className=valid?"good":"bad";
  $("verdict").textContent=valid?"Genuine and unchanged":"Do not trust this record. Failed: "+failed.join(", ");
});
act(async()=>{
  if(native) for(const tool of pageTools) await native.registerTool(tool);
  $("tools").textContent=native?"Using this browser’s built-in agent tools (WebMCP).":"This browser has no built-in agent tools, so the page calls them directly.";
  show(await call("view"));
});
