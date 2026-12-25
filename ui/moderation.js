"use strict";
const $=id=>document.getElementById(id);
let token="", before=null, oldest=null, generation=0, loading=0;
const status=(message,error=false)=>{
    $("status").textContent=message;
    $("status").classList.toggle("error",error);
};
const time=value=>new Date(value*1000).toLocaleString();
const expiry=value=>value==null?"Permanent":time(value);
function button(label,callback){
    const b=document.createElement("button");
    b.type="button";
    b.textContent=label;
    b.addEventListener("click",callback);
    return b;
}
function rows(id,data,render){
    const body=$(id);
    body.replaceChildren();
    for(const item of data){
        const tr=document.createElement("tr");
        for(const field of render(item)){
            const td=document.createElement("td");
            if(field instanceof Node) td.append(field);
            else td.textContent=String(field??"");
            tr.append(td);
        }
        body.append(tr);
    }
}
function lock(){
    generation++;
    token="";
    $("secret").value="";
    $("login").hidden=false;
    $("dashboard").hidden=true;
    $("logout").hidden=true;
    for(const id of ["online","messages","accounts","reports","actions","audit","terms"]){
        $(id).replaceChildren();
    }
    for(const id of ["query","account-filter","message-id","target","reason","report-id","report-reason","term"]){
        $(id).value="";
    }
    $("scope").value="global";
    before=oldest=null;
}
async function api(endpoint,data){
    const auth=token;
    const response=await fetch("/api/admin/"+endpoint,{
        method:"POST",
        headers:{"Content-Type":"application/json","Authorization":"Bearer "+auth},
        body:JSON.stringify(data),
        cache:"no-store"
    });
    const result=await response.json();
    if(response.status===401 && auth===token) lock();
    if(!response.ok) throw new Error(result.error||("HTTP "+response.status));
    return result;
}
function selectAccount(account){
    $("target").value=account;
    $("reason").focus();
}
function restrictions(a){
    return ["mute","ban"].filter(k=>a[k]).map(k=>k.toUpperCase()+" until "+expiry(a[k].expires)+": "+a[k].reason).join("; ")||"—";
}
function render(v){
    $("online-count").textContent=String(v.online_count);
    $("online").replaceChildren();
    for(const p of v.online_players){
        $("online").append(button(p.character+" ("+p.account+")",()=>selectAccount(p.account)));
    }
    rows("messages",v.messages,m=>[
        m.id,time(m.at),m.channel.toUpperCase(),
        button(m.sender+" ("+m.account+")",()=>selectAccount(m.account)),
        m.recipient?m.recipient+" ("+m.recipient_account+")":"—",m.body,m.raw
    ]);
    oldest=v.messages.length?v.messages[v.messages.length-1].id:null;
    $("older").disabled=v.messages.length<100;
    rows("accounts",v.accounts,a=>[
        button(a.name,()=>selectAccount(a.name)),a.characters||"—",a.online||"—",restrictions(a)
    ]);
    rows("reports",v.reports,p=>[
        p.id,p.reporter,"#"+p.message+" · "+p.sender+" · "+p.channel,
        p.reason,p.status+(p.resolution?": "+p.resolution:""),
        button("Review",()=>{
            $("report-id").value=p.id;
            $("message-id").value=p.message;
            $("scope").value=p.channel;
            $("query").value="";
            $("account-filter").value="";
            before=null;
            refresh();
        })
    ]);
    rows("actions",v.actions,a=>[
        time(a.at),a.account_name,a.actor,a.action,a.reason,
        ["mute","ban"].includes(a.action)?expiry(a.expires):"—"
    ]);
    rows("audit",v.audit,a=>[time(a.at),a.action,a.detail]);
    $("spam").checked=v.settings.spam;
    $("block-links").checked=v.settings.block_links;
    $("terms").replaceChildren();
    for(const term of v.terms){
        $("terms").append(button(term,()=>{$("term").value=term;}));
    }
}
function filters(){
    const id=$("message-id").value;
    return {scope:$("scope").value,query:$("query").value.trim(),
            account:$("account-filter").value.trim(),before,
            message_id:id?Number(id):null};
}
async function refresh(silent=false){
    if(!token) return false;
    const g=++generation;
    loading++;
    try{
        const result=await api("view",filters());
        if(g!==generation||!token) return false;
        render(result);
        if(!silent) status("Updated.");
        return true;
    }catch(error){
        if(g===generation||!token) status(error.message,true);
        return false;
    }finally{
        loading--;
    }
}
async function perform(endpoint,data,message){
    if(!token) return;
    try{
        await api(endpoint,data);
        status(message);
        // Do not repeatedly query PM history just to update the other panels.
        $("scope").value="global";
        $("message-id").value="";
        before=null;
        await refresh(true);
    }catch(error){
        status(error.message,true);
    }
}
$("login-form").addEventListener("submit",async event=>{
    event.preventDefault();
    token=$("secret").value;
    $("secret").value="";
    if(await refresh()){
        $("login").hidden=true;
        $("dashboard").hidden=false;
        $("logout").hidden=false;
    }else lock();
});
$("logout").addEventListener("click",()=>{lock();status("Dashboard locked.");});
$("search-form").addEventListener("submit",event=>{event.preventDefault();before=null;refresh();});
$("older").addEventListener("click",()=>{if(oldest){before=oldest;refresh();}});
$("scope").addEventListener("change",()=>{before=null;});
$("action-form").addEventListener("submit",event=>{
    event.preventDefault();
    const account=$("target").value.trim(),kind=$("kind").value.toLowerCase();
    const minutes=Number($("minutes").value),reason=$("reason").value.trim();
    if(["ban","kick"].includes(kind)&&!confirm(kind.toUpperCase()+" "+account+"? This immediately revokes the current session.")) return;
    perform("action",{account,kind,minutes,reason},"Moderation action recorded.");
});
$("report-form").addEventListener("submit",event=>{
    event.preventDefault();
    perform("report",{id:Number($("report-id").value),status:$("resolution").value,
            reason:$("report-reason").value.trim()},"Report closed.");
});
$("term-form").addEventListener("submit",event=>{
    event.preventDefault();
    perform("term",{term:$("term").value.trim(),enabled:true},"Blacklist updated.");
});
$("remove-term").addEventListener("click",()=>
    perform("term",{term:$("term").value.trim(),enabled:false},"Blacklist updated."));
for(const [id,key] of [["spam","spam"],["block-links","block_links"]]){
    $(id).addEventListener("change",()=>perform("setting",{key,enabled:$(id).checked},"Rule updated."));
}
setInterval(()=>{
    if(token&&!loading&&!$("dashboard").hidden&&$("live").checked&&
       $("scope").value==="global"&&!before&&!$("message-id").value) refresh(true);
},3000);
