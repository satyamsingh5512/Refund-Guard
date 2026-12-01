"use server";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { revalidatePath } from "next/cache";
import { api, ApiError, login, TOKEN_COOKIE } from "@/lib/api";

export async function loginAction(formData: FormData) {
  const username = String(formData.get("username") ?? "").trim();
  const password = String(formData.get("password") ?? "");
  const token = username && password ? await login(username, password) : null;
  if (!token) redirect("/login?error=1");
  (await cookies()).set(TOKEN_COOKIE, token, {
    httpOnly: true,
    sameSite: "strict",
    secure: process.env.COOKIE_SECURE === "true",
    path: "/",
    maxAge: 8 * 60 * 60,
  });
  redirect("/");
}

export async function logoutAction() {
  (await cookies()).delete(TOKEN_COOKIE);
  redirect("/login");
}

export async function decideAction(formData: FormData) {
  const id = Number(formData.get("decision_id"));
  const approved = formData.get("decision") === "approve";
  const note = String(formData.get("note") ?? "").slice(0, 1000) || null;
  if (!Number.isInteger(id)) redirect("/");
  try {
    await api(`/approvals/${id}/decision`, { method: "POST", body: JSON.stringify({ approved, note }) });
  } catch (e) {
    const code = e instanceof ApiError ? e.code : "error";
    redirect(`/approvals/${id}?error=${encodeURIComponent(code)}`);
  }
  revalidatePath("/");
  redirect(`/approvals/${id}?done=${approved ? "approved" : "rejected"}`);
}

export async function submitTicketAction(formData: FormData) {
  const customer_id = String(formData.get("customer_id") ?? "");
  const text = String(formData.get("text") ?? "").trim();
  if (!customer_id || !text) redirect("/submit?error=missing");
  let ticketId: string;
  try {
    const res = await api<{ ticket: { id: string } }>("/tickets", {
      method: "POST",
      body: JSON.stringify({ customer_id, text, channel: "web", source: "demo" }),
    });
    ticketId = res.ticket.id;
  } catch (e) {
    const code = e instanceof ApiError ? e.code : "error";
    redirect(`/submit?error=${encodeURIComponent(code)}`);
  }
  redirect(`/tickets/${ticketId}`);
}

export async function resetDemoAction() {
  try {
    await api("/demo/reset", { method: "POST", body: "{}" });
  } catch {
    redirect("/tickets?reset=failed");
  }
  revalidatePath("/");
  redirect("/tickets?reset=done");
}
