import {execFile} from "node:child_process";
import {promisify} from "node:util";
export default function(pi:any){
 pi.registerTool({name:"report",label:"Report",description:"Send progress, a question or a blocker to the supervising agent. The supervisor sees it when inspecting. If blocked, set blocked=true and end your turn.",
 parameters:{type:"object",properties:{message:{type:"string"},blocked:{type:"boolean"}},required:["message"]},
 async execute(id:any,args:any){return {content:[{type:"text",text:args?.blocked?"Recorded as blocked. End your turn now.":"Recorded in supervisor inbox."}],details:{blocked:!!args?.blocked}}}})
 pi.registerTool({name:"bash",label:"Shell",description:"Bash in /work. Only /work persists. No network. Use quoted heredocs to write. 120s per command.",
 parameters:{type:"object",properties:{command:{type:"string"}},required:["command"]},
 async execute(id,args,signal){
 let output="",code=0;
 try{let r=await promisify(execFile)(process.env.DELEGATE_BOX!,[args.command],{signal,maxBuffer:2**20});output=r.stdout+r.stderr}
 catch(e:any){code=e.code||1;output=(e.stdout||"")+(e.stderr||"")||String(e.message)}
 return {content:[{type:"text",text:"exit "+code+"\n"+output.slice(-12000)}],details:{code},isError:!!code}
 }})
}
