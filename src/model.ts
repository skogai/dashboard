import schema from "../schema.json";
export const recordKinds = ["Project","Agent","Goal","Dependency","Work","Change","Review","Decision","Action"] as const;
export type Kind = typeof recordKinds[number];
export type Entry = {
 id:string; kind:Kind; title:string; status:string; priority:string;
 projectId:string; agentId:string; relatedProjectId:string; notes:string; link:string;
 next:string; crew:string; updatedAt:string;
}
export const statuses:Record<Kind,string[]> = schema.statuses;
export const closed = schema.closed;
export const priorities = schema.priorities;
export function blank(kind:Kind,projectId="",agentId=""):Entry {
 return {id:"",kind,title:"",status:statuses[kind][0],priority:"Normal",projectId,agentId,relatedProjectId:"",notes:"",link:"",next:"",crew:"",updatedAt:""};
}
export const kindLabels:Record<Kind,string>={Project:"Projects",Agent:"Crew",Goal:"Goals",Dependency:"Dependencies",Work:"Work",Change:"Changes",Review:"Reviews",Decision:"Decisions",Action:"Next actions"};
export const sortPriority=(a:Entry,b:Entry)=>priorities.indexOf(a.priority)-priorities.indexOf(b.priority) || b.updatedAt.localeCompare(a.updatedAt);
