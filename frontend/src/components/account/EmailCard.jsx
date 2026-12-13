import { Button, Label, TextInput } from "@gravity-ui/uikit";
import PropTypes from "prop-types";
import { useEffect, useRef, useState } from "react";

import { useEmailRefresh } from "../../hooks/useEmailRefresh";
import {
  changeEmail,
  getEmailStatus,
  me,
  resendEmailVerification,
} from "../../services/api";
import { extractErrorMessage } from "../../services/errors";
import { deliveryMessage, isQueued } from "../../utils/emailDelivery";
import { PageActions, PageNotice } from "../ui/PageShell";
import { FormActions, SectionCard } from "../ui/primitives";

function useSecondsRemaining(deadline) {
  const [now, setNow] = useState(Date.now);
  const remaining = Math.max(0, Math.ceil((deadline - now) / 1000));
  const active = remaining > 0;
  useEffect(() => {
    if (!active) return;
    const tick = () => setNow(Date.now());
    const immediate = setTimeout(tick, 0);
    const timer = setInterval(tick, 1000);
    return () => {
      clearTimeout(immediate);
      clearInterval(timer);
    };
  }, [active, deadline]);
  return remaining;
}

function retryDeadline(response) {
  const seconds = Number(
    response.data?.retry_after_seconds || response.headers?.["retry-after"],
  );
  return seconds > 0
    ? Date.now() + seconds * 1000
    : Date.parse(response.data?.next_allowed_at) || 0;
}

export default function EmailCard({ profile, pendingAddress, onUpdated }) {
  const [draft, setDraft] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [retryAt, setRetryAt] = useState(0);
  const refreshing = useRef(false);
  const { email, email_verified: verified, email_delivery: delivery } = profile;
  const target = delivery?.email || pendingAddress || (!verified && email);
  const pending = target && target !== email;
  const queued = isQueued(delivery);
  const seconds = useSecondsRemaining(
    Math.max(retryAt, Date.parse(delivery?.next_allowed_at) || 0),
  );
  const message = deliveryMessage(delivery);
  const heading = useRef(null);

  useEffect(() => {
    if (window.location.hash === "#email") {
      heading.current?.focus();
    }
  }, []);

  async function reload() {
    try {
      const [current, addresses] = await Promise.all([
        me(),
        getEmailStatus().catch(() => null),
      ]);
      const { email, email_verified, email_delivery } = current;
      onUpdated({ email, email_verified, email_delivery }, addresses);
      setError("");
    } catch {
      setError("Не удалось обновить статус почты. Попробуй ещё раз.");
    }
  }

  async function refresh() {
    if (busy || refreshing.current) return;
    refreshing.current = true;
    setBusy(true);
    await reload();
    refreshing.current = false;
    setBusy(false);
  }
  useEmailRefresh(refresh, Boolean(target));

  async function onResend() {
    setBusy(true);
    setError("");
    try {
      const result = await resendEmailVerification();
      onUpdated({ email_delivery: result.delivery });
      setRetryAt(0);
    } catch (err) {
      const response = err?.response;
      if (response?.status === 429) {
        const deadline = retryDeadline(response);
        setRetryAt(deadline);
        if (!deadline) setError("Слишком много запросов. Попробуй позже.");
      } else if (response?.data?.error_code === "EMAIL_ALREADY_VERIFIED") {
        await reload();
      } else {
        setError(
          "Не удалось запросить письмо. Обнови статус или попробуй ещё раз.",
        );
      }
    } finally {
      setBusy(false);
    }
  }

  async function onSave(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const addresses = await changeEmail(draft);
      setDraft(null);
      setRetryAt(0);
      onUpdated(
        {
          email: addresses.email,
          email_verified: addresses.verified,
          email_delivery: null,
        },
        addresses,
      );
      await reload();
    } catch (err) {
      setError(
        err?.response
          ? extractErrorMessage(err, "Не удалось изменить адрес.")
          : "Не удалось изменить адрес. Проверь подключение.",
      );
    } finally {
      setBusy(false);
    }
  }

  return (
    <SectionCard id="email" style={{ overflowWrap: "anywhere" }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 12,
          flexWrap: "wrap",
        }}
      >
        <h3
          ref={heading}
          tabIndex={-1}
          style={{ margin: 0, fontSize: 18, scrollMarginTop: 120 }}
        >
          Email
        </h3>
        {email && (
          <Label theme={verified ? "success" : "warning"}>
            {verified ? "Подтверждён" : "Не подтверждён"}
          </Label>
        )}
      </div>
      <b>{email || "Адрес не указан"}</b>
      {pending && (
        <div>
          Ожидает подтверждения: <b>{target}</b>
        </div>
      )}
      {message && (
        <PageNotice
          tone={
            delivery.status === "error"
              ? "danger"
              : delivery.status === "sent"
                ? "success"
                : "info"
          }
        >
          {message}
        </PageNotice>
      )}
      {error && <PageNotice tone="danger">{error}</PageNotice>}
      {draft === null ? (
        <>
          {target && !queued && seconds > 0 && (
            <span>Повторная отправка через {seconds} с.</span>
          )}
          <PageActions>
            {target && (
              <Button
                view="normal"
                disabled={busy || queued || seconds > 0}
                onClick={onResend}
              >
                Отправить повторно
              </Button>
            )}
            <Button
              view="outlined"
              disabled={busy}
              onClick={() => {
                setError("");
                setDraft(email || "");
              }}
            >
              Изменить адрес
            </Button>
            <Button view="outlined" loading={busy} onClick={refresh}>
              Обновить статус
            </Button>
          </PageActions>
        </>
      ) : (
        <form onSubmit={onSave} style={{ display: "grid", gap: 12 }}>
          <TextInput
            size="l"
            label="Новый email"
            type="email"
            value={draft}
            onUpdate={setDraft}
            name="joutak__email"
            autoComplete="email"
            required
            disabled={busy}
          />
          <FormActions>
            <Button
              view="flat"
              type="button"
              onClick={() => {
                setDraft(null);
                setError("");
              }}
              disabled={busy}
            >
              Отмена
            </Button>
            <Button
              view="action"
              type="submit"
              loading={busy}
              disabled={
                !draft.trim() ||
                draft.trim() === email ||
                draft.trim() === target
              }
            >
              Сохранить
            </Button>
          </FormActions>
          <span>
            После подтверждения новый адрес станет основным для аккаунта.
          </span>
        </form>
      )}
    </SectionCard>
  );
}

EmailCard.propTypes = {
  profile: PropTypes.shape({
    email: PropTypes.string,
    email_verified: PropTypes.bool,
    email_delivery: PropTypes.object,
  }).isRequired,
  pendingAddress: PropTypes.string,
  onUpdated: PropTypes.func.isRequired,
};
