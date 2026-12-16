import {execFile} from "node:child_process";
import {promisify} from "node:util";
export default function(pi:any){
 pi.registerTool({name:"report",label:"Report",description:"Send progress or a question to the supervising agent. The supervisor can see it when polling. If blocked, end your turn after reporting.",
 parameters:{type:"object",properties:{message:{type:"string"}},required:["message"]},
 async execute(){return {content:[{type:"text",text:"Recorded in supervisor inbox."}],details:{}}}})
 pi.registerTool({name:"bash",label:"Shell",description:"Bash in /work. Only /work persists. No network. Use quoted heredocs to write. 120s per command.",
 parameters:{type:"object",properties:{command:{type:"string"}},required:["command"]},
 async execute(id,args,signal){
 let output="",code=0;
 try{let r=await promisify(execFile)(process.env.DELEGATE_BOX!,[args.command],{signal,maxBuffer:2**20});output=r.stdout+r.stderr}
 catch(e:any){code=e.code||1;output=(e.stdout||"")+(e.stderr||"")||String(e.message)}
 return {content:[{type:"text",text:"exit "+code+"\n"+output.slice(-12000)}],details:{code},isError:!!code}
 }})
}
