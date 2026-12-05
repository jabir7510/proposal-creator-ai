import type { components } from "./schema";

type S = components["schemas"];
export type Me = S["MeOut"];
export type TokenOut = S["TokenOut"];
export type Permission = S["Permission"];
export type RoleDefinition = S["RoleDefinitionOut"];
export type RoleCreate = S["RoleCreate"];
export type RoleUpdate = S["RoleUpdate"];
export type ProspectSummary = S["ProspectSummary"];
export type ProspectDetail = S["ProspectDetail"];
export type ProspectCreate = S["ProspectCreate"];
export type ProspectUpdate = S["ProspectUpdate"];
export type ProspectStatus = S["ProspectStatus"];
export type ContactIn = S["ContactIn"];
export type ContactOut = S["ContactOut"];
export type DashboardSummary = S["DashboardSummary"];
export type Member = S["MemberOut"];
export type ChatReply = S["ChatReplyOut"];
export interface Page<T> {
  items: T[];
  next_cursor?: string | null;
}
