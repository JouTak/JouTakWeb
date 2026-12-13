import "./pay.css";

import { Button, Loader } from "@gravity-ui/uikit";
import { useMemo, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import {
  PageActions,
  PageNotice,
  PagePanel,
  PageShell,
} from "../../components/ui/PageShell.jsx";
import { useAuthProfile } from "../../hooks/useAuthProfile";
import { useEmailRefresh } from "../../hooks/useEmailRefresh";
import { useThemePreference } from "../../theme/themeContext.js";

const PAYMENT_FORM_URL = "https://forms.yandex.ru/u/6515e3dcd04688fca3cc271b";

function PaymentForm() {
  const { theme } = useThemePreference();
  const [loadedFrameUrl, setLoadedFrameUrl] = useState("");
  const iframeUrl = useMemo(
    () => `${PAYMENT_FORM_URL}?iframe=1&theme=${theme}`,
    [theme],
  );
  const frameReady = loadedFrameUrl === iframeUrl;

  function handleFrameLoad() {
    setLoadedFrameUrl(iframeUrl);
  }

  return (
    <PagePanel className="pay-form-panel">
      <div className="pay-form-heading">
        <div>
          <h2>Форма оплаты</h2>
          <p>
            Форма откроется ниже. Если браузер блокирует встроенный контент,
            используй ссылку «Открыть форму отдельно».
          </p>
        </div>
        <PageNotice tone="info">
          Платёж оформляется на защищённой странице Яндекс Форм.
        </PageNotice>
      </div>

      <a
        className="pay-external-link"
        href={PAYMENT_FORM_URL}
        target="_blank"
        rel="noopener noreferrer"
      >
        Открыть форму отдельно ↗
      </a>
      <div className="pay-frame-shell" aria-busy={!frameReady}>
        {!frameReady && (
          <div className="pay-frame-loading" aria-live="polite">
            <Loader size="l" />
            <span>Загружаем защищённую форму…</span>
          </div>
        )}
        <iframe
          className="pay"
          src={iframeUrl}
          name="ya-form-6515e3dcd04688fca3cc271b"
          title="Форма оплаты JouTak"
          loading="lazy"
          referrerPolicy="strict-origin-when-cross-origin"
          sandbox="allow-forms allow-popups allow-same-origin allow-scripts"
          onLoad={handleFrameLoad}
        />
      </div>
    </PagePanel>
  );
}

function PaymentAccess() {
  const navigate = useNavigate();
  const location = useLocation();
  const { profile, loadingProfile, error, refreshProfile } =
    useAuthProfile(false);
  const [opened, setOpened] = useState(false);
  const blocked =
    profile?.email_verified === false ||
    error?.response?.data?.error_code === "EMAIL_VERIFICATION_REQUIRED";
  useEmailRefresh(refreshProfile, blocked);

  if (loadingProfile)
    return (
      <PagePanel>
        <Loader size="m" />
      </PagePanel>
    );
  if (blocked) {
    return (
      <PagePanel className="pay-form-panel">
        <PageNotice tone="warning">
          Для оформления проходки нужно подтвердить почту
        </PageNotice>
        <PageActions>
          <Button
            view="action"
            size="l"
            onClick={() => navigate("/account/security#email")}
          >
            Перейти в профиль
          </Button>
          <Button view="outlined" size="l" onClick={refreshProfile}>
            Обновить статус
          </Button>
        </PageActions>
      </PagePanel>
    );
  }
  if (error || (profile && profile.email_verified !== true)) {
    return (
      <PagePanel className="pay-form-panel">
        <PageNotice tone="danger">
          Не удалось проверить доступ к оформлению проходки.
        </PageNotice>
        <PageActions>
          <Button view="outlined" onClick={refreshProfile}>
            Повторить
          </Button>
        </PageActions>
      </PagePanel>
    );
  }
  if (!profile) {
    const next = location.pathname + location.search + location.hash;
    return (
      <PagePanel className="pay-form-panel">
        <PageNotice>
          Для оформления проходки войди в аккаунт или зарегистрируйся.
        </PageNotice>
        <PageActions>
          <Button
            view="action"
            size="l"
            onClick={() => navigate("/login?next=" + encodeURIComponent(next))}
          >
            Войти в аккаунт
          </Button>
        </PageActions>
      </PagePanel>
    );
  }
  if (opened) return <PaymentForm />;
  return (
    <PagePanel>
      <Button view="action" size="l" onClick={() => setOpened(true)}>
        Оформить проходку
      </Button>
    </PagePanel>
  );
}

export default function Pay() {
  const navigate = useNavigate();
  return (
    <PageShell
      eyebrow="JouTak SMP"
      title="Оплата доступа"
      description="JouTak существует на взносы игроков: деньги идут на хостинг и поддержку сервера, а не на игровые преимущества."
    >
      <PagePanel className="pay-intro">
        <div>
          <h2>Как устроен взнос</h2>
          <p>
            Можно выбрать любую сумму не ниже минимальной. Чем устойчивее общий
            ежемесячный сбор, тем надёжнее работает сервер. Дополнительная
            оплата не даёт привилегий и не влияет на игровой баланс.
          </p>
        </div>
        <PageActions>
          <Button view="outlined" size="l" onClick={() => navigate("/joutak")}>
            Вернуться к серверу
          </Button>
        </PageActions>
      </PagePanel>

      <PaymentAccess />
    </PageShell>
  );
}
