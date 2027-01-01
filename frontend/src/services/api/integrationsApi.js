import { sessionGet, sessionPost } from "../auth/sessionClient";
import { nextcloudAuthorizationUrl } from "../urlSafety";

export async function getNextcloud() {
  const { data } = await sessionGet("/integrations/nextcloud");
  return data;
}

export async function startNextcloud(operation) {
  const { data } = await sessionPost("/integrations/nextcloud/start", {
    operation,
  });
  window.location.assign(nextcloudAuthorizationUrl(data.authorization_url));
}

export async function previewNextcloud(attemptId) {
  const { data } = await sessionPost("/integrations/nextcloud/preview", {
    attempt_id: attemptId,
  });
  return data;
}

export function confirmNextcloud(attemptId) {
  return sessionPost("/integrations/nextcloud/confirm", {
    attempt_id: attemptId,
  });
}

export function cancelNextcloud(attemptId) {
  return sessionPost("/integrations/nextcloud/cancel", {
    attempt_id: attemptId,
  });
}

export function unlinkNextcloud(accountId) {
  return sessionPost("/integrations/nextcloud/unlink", {
    account_id: accountId,
  });
}
