import { Button } from "@gravity-ui/uikit";
import { useCallback, useEffect, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import {
  cancelNextcloud,
  confirmNextcloud,
  getNextcloud,
  previewNextcloud,
  startNextcloud,
  unlinkNextcloud,
} from "../../../services/api/integrationsApi";
import { PageActions, PageNotice } from "../../ui/PageShell";
import { SectionCard } from "../../ui/primitives";
import styles from "./NextcloudCard.module.css";
import NextcloudDetails from "./NextcloudDetails";
import { formatTime, useExpired } from "./time";

const uuid = /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i;
const errors = {
  404: "Попытка привязки истекла или уже завершена. Начни заново.",
  409: "Привязка изменилась. Проверь текущий аккаунт и попробуй снова.",
  429: "Слишком много попыток. Попробуй через несколько минут.",
  503: "Привязка Nextcloud временно недоступна.",
};

function CloudFlow({ attempt, finish, callback }) {
  const [data, setData] = useState(null);
  const [retry, setRetry] = useState(0);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [unlinking, setUnlinking] = useState(false);
  const expired = useExpired(data?.expires_at);

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const result = attempt
          ? await previewNextcloud(attempt)
          : await getNextcloud();
        if (active) setData(result);
      } catch (err) {
        if (active) setError(err);
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, [attempt, retry]);

  async function run(action, success) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await action();
      if (success) finish(success);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  const code = error?.response?.status;
  const obsolete = code === 409 || (attempt && code === 404);
  const replacing = data?.operation === "replace";
  const start = (operation) => run(() => startNextcloud(operation));
  return (
    <>
      {callback === "reconnected" &&
        data?.linked &&
        data.status === "fresh" && (
          <PageNotice tone="success">
            Доступ к Nextcloud восстановлен.
          </PageNotice>
        )}
      {error && (
        <PageNotice tone="danger">
          {errors[code] ||
            "Не удалось выполнить запрос. Проверь соединение и попробуй ещё раз."}
        </PageNotice>
      )}
      {expired && (
        <PageNotice tone="warning">
          Время подтверждения истекло. Начни привязку заново.
        </PageNotice>
      )}
      {obsolete || expired ? (
        <PageActions>
          <Button size="l" onClick={() => finish()}>
            К текущей привязке
          </Button>
        </PageActions>
      ) : !data ? (
        error ? (
          <PageActions>
            <Button
              size="l"
              onClick={() => {
                setError(null);
                setRetry((value) => value + 1);
              }}
            >
              Повторить запрос
            </Button>
            {attempt && (
              <Button size="l" onClick={() => finish()}>
                Назад
              </Button>
            )}
          </PageActions>
        ) : (
          <div role="status">Загружаем данные Nextcloud…</div>
        )
      ) : attempt ? (
        <>
          <strong>
            {replacing
              ? "Проверь новый аккаунт"
              : "Проверь аккаунт перед привязкой"}
          </strong>
          {replacing && (
            <PageNotice tone="warning">
              После подтверждения аккаунт с ID {data.previous_sub} будет
              отвязан. Его группы перестанут учитываться.
            </PageNotice>
          )}
          <NextcloudDetails account={data} preview />
          <p className={styles.muted}>
            Подтверди выбор до {formatTime(data.expires_at)}. После привязки
            сайт будет автоматически обновлять профиль и группы.
          </p>
          <PageActions>
            <Button
              size="l"
              view="action"
              disabled={busy}
              onClick={() =>
                run(
                  () => confirmNextcloud(attempt),
                  replacing ? "Аккаунт заменён." : "Аккаунт привязан.",
                )
              }
            >
              {replacing ? "Подтвердить замену" : "Подтвердить привязку"}
            </Button>
            <Button
              size="l"
              disabled={busy}
              onClick={() =>
                run(() => cancelNextcloud(attempt), "Привязка отменена.")
              }
            >
              Отмена
            </Button>
          </PageActions>
        </>
      ) : !data.linked ? (
        <>
          <p className={styles.muted}>
            Привяжи аккаунт cloud.joutak.ru, чтобы получить доступ к функциям
            своих групп. Профиль и группы обновляются автоматически каждые 10
            минут.
          </p>
          <PageActions>
            <Button
              size="l"
              view="action"
              disabled={busy}
              onClick={() => start("connect")}
            >
              Привязать Nextcloud
            </Button>
          </PageActions>
        </>
      ) : (
        <>
          <NextcloudDetails account={data} />
          {unlinking ? (
            <>
              <PageNotice tone="warning">
                Отвязать аккаунт {data.username || data.sub}? Доступ через
                группы Nextcloud исчезнет сразу. Группы, назначенные вручную,
                сохранятся.
              </PageNotice>
              <PageActions>
                <Button
                  size="l"
                  view="outlined-danger"
                  disabled={busy}
                  onClick={() =>
                    run(
                      () => unlinkNextcloud(data.account_id),
                      "Аккаунт отвязан.",
                    )
                  }
                >
                  Подтвердить отвязку
                </Button>
                <Button
                  size="l"
                  disabled={busy}
                  onClick={() => setUnlinking(false)}
                >
                  Отмена
                </Button>
              </PageActions>
            </>
          ) : (
            <PageActions>
              {data.status === "authorization_required" && (
                <Button
                  size="l"
                  view="action"
                  disabled={busy}
                  onClick={() => start("reconnect")}
                >
                  Восстановить доступ
                </Button>
              )}
              <Button
                size="l"
                view="outlined"
                disabled={busy}
                onClick={() => start("replace")}
              >
                Сменить аккаунт
              </Button>
              <Button
                size="l"
                view="flat-danger"
                disabled={busy}
                onClick={() => setUnlinking(true)}
              >
                Отвязать
              </Button>
            </PageActions>
          )}
        </>
      )}
    </>
  );
}

export default function NextcloudCard({ onChanged } = {}) {
  const { search, hash, pathname } = useLocation();
  const navigate = useNavigate();
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const params = new URLSearchParams(search);
  const callback = params.get("link");
  const attempt = callback === "confirm" ? params.get("attempt") : null;
  const failed =
    callback === "error" || (callback === "confirm" && !uuid.test(attempt));

  const finish = useCallback(
    (message = "") => {
      setNotice(message);
      if (message) void onChanged?.();
      const rest = new URLSearchParams(search);
      rest.delete("link");
      rest.delete("attempt");
      if (rest.toString() !== search.slice(1)) {
        navigate(
          { pathname, search: rest.toString(), hash },
          { replace: true },
        );
      } else {
        setRevision((value) => value + 1);
      }
    },
    [navigate, pathname, search, hash, onChanged],
  );

  useEffect(() => {
    if (hash === "#linked") {
      const title = document.getElementById("nextcloud-title");
      title?.focus({ preventScroll: true });
      document.getElementById("linked")?.scrollIntoView?.({ block: "start" });
    }
  }, [hash, search]);

  return (
    <SectionCard
      id="linked"
      className={styles.card}
      aria-labelledby="nextcloud-title"
    >
      <div className={styles.heading}>
        <h3 className={styles.title} id="nextcloud-title" tabIndex={-1}>
          Nextcloud
        </h3>
        <span className={styles.muted}>cloud.joutak.ru</span>
      </div>
      {failed ? (
        <PageNotice tone="danger">
          Не удалось завершить авторизацию в Nextcloud. Проверь выбранный
          аккаунт и попробуй снова.
        </PageNotice>
      ) : (
        notice && <PageNotice tone="success">{notice}</PageNotice>
      )}
      <CloudFlow
        key={`${search}:${revision}`}
        attempt={failed ? null : attempt}
        callback={callback}
        finish={finish}
      />
    </SectionCard>
  );
}
