/** Liquid Glass explicit confirmation modal for destructive or mutating actions. */

import { apiJson } from "./api.js";
import { toast } from "./nav.js";

const sheet = document.getElementById("approvalSheet");
const titleEl = document.getElementById("apprTitle");
const summaryEl = document.getElementById("apprSummary");
const conseqEl = document.getElementById("apprConsequence");
const allowBtn = document.getElementById("apprAllowBtn");
const denyBtn = document.getElementById("apprDenyBtn");

let pendingResolve = null;

export function showApprovalPrompt(approval) {
  return new Promise((resolve) => {
    pendingResolve = resolve;
    titleEl.textContent = `Confirm: ${approval.action}`;
    summaryEl.textContent = approval.summary || "This operation requires your confirmation.";
    conseqEl.textContent = approval.consequence || "";
    sheet.classList.add("open");
  });
}

async function resolveDecision(approve) {
  sheet.classList.remove("open");
  if (pendingResolve) {
    const fn = pendingResolve;
    pendingResolve = null;
    fn(approve);
  }
}

allowBtn.addEventListener("click", () => resolveDecision(true));
denyBtn.addEventListener("click", () => resolveDecision(false));

export async function handleServerApproval(approval, onExecuted) {
  const approved = await showApprovalPrompt(approval);
  const res = await apiJson(`/api/approvals/${encodeURIComponent(approval.id)}/decide`, {
    method: "POST",
    body: { approve: approved },
  });
  if (!approved) {
    toast("Action cancelled");
    return res;
  }
  toast("Approved action executed");
  if (onExecuted) await onExecuted(res);
  return res;
}
