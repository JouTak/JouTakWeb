import { get as getWebAuthnCredential } from "@github/webauthn-json";
import { Button, Modal, TextInput, useToaster } from "@gravity-ui/uikit";
import PropTypes from "prop-types";
import { useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

import {
  announceAuthenticatedSession,
  authenticateMfaCode,
  authenticateWithWebAuthnCredential,
  doLogin,
  doSignupAndLogin,
  finalizeSessionAuthentication,
  getMfaConfig,
  getWebAuthnRequestOptions,
  me,
  requestPasswordReset,
} from "../services/api";
import { extractErrorMessage } from "../services/errors";
import { isSafeInternalPath } from "../services/urlSafety";
import { deliveryMessage, passwordResetNotice } from "../utils/emailDelivery";
import { markPostSignupPersonalizationSession } from "../utils/personalizationNotice";
import { needsPersonalization } from "../utils/profileState";
import styles from "./AuthModal.module.css";

export default function AuthModal({ open = false, ...props }) {
  return open ? <AuthModalContent {...props} /> : null;
}

function AuthModalContent({ onClose, successRedirectTo = null }) {
  const open = true;
  const navigate = useNavigate();
  const location = useLocation();
  const [signupProfile, setSignupProfile] = useState(null);
  const [exchangePending, setExchangePending] = useState(false);
  const [mode, setMode] = useState("login");
  const [busy, setBusy] = useState(false);

  const [login, setLogin] = useState("");
  const [password, setPassword] = useState("");

  const [suEmail, setSuEmail] = useState("");
  const [suPassword, setSuPassword] = useState("");
  const [suPassword2, setSuPassword2] = useState("");
  const [resetEmail, setResetEmail] = useState("");
  const [resetError, setResetError] = useState("");
  const [resetSuccess, setResetSuccess] = useState("");
  const [mfaCode, setMfaCode] = useState("");
  const [mfaError, setMfaError] = useState("");
  const [mfaTypes, setMfaTypes] = useState([]);
  const [passkeyLoginEnabled, setPasskeyLoginEnabled] = useState(false);
  const loginInputRef = useRef(null);
  const signupEmailInputRef = useRef(null);
  const resetEmailInputRef = useRef(null);
  const mfaCodeInputRef = useRef(null);

  const toaster = useToaster();
  const isLogin = mode === "login";
  const isResetPassword = mode === "reset-password";
  const created = mode === "created";
  const isSignup = mode === "signup";
  const isMfa = mode === "mfa";
  const passkeySupported =
    typeof window !== "undefined" && "PublicKeyCredential" in window;

  const title = useMemo(() => {
    if (created) return "Аккаунт создан";
    if (isResetPassword) return "Сброс пароля";
    if (isMfa) return "Подтверждение входа";
    if (isLogin) return "Вход";
    return "Регистрация";
  }, [created, isLogin, isMfa, isResetPassword]);

  const subtitle = useMemo(() => {
    if (created) return "Подтверждение почты";
    if (isResetPassword) return "Отправим одноразовую ссылку на ваш email.";
    if (isMfa) return "Завершаем защищённый вход в аккаунт.";
    if (isLogin) return "Продолжайте с того места, где остановились.";
    return "Один аккаунт для проектов и событий ITMOcraft.";
  }, [created, isLogin, isMfa, isResetPassword]);

  const safeSuccessRedirectTo = useMemo(() => {
    if (isSafeInternalPath(successRedirectTo)) {
      return /^\/login(?:[/?#]|$)/i.test(successRedirectTo)
        ? "/"
        : successRedirectTo;
    }
    return null;
  }, [successRedirectTo]);

  function resetForms() {
    setLogin("");
    setPassword("");
    setSuEmail("");
    setSuPassword("");
    setSuPassword2("");
    setResetEmail("");
    setResetError("");
    setResetSuccess("");
    setMfaCode("");
    setMfaError("");
    setMfaTypes([]);
  }

  function close({ notifyParent = true } = {}) {
    resetForms();
    setBusy(false);
    if (notifyParent) onClose?.();
  }

  useEffect(() => {
    let cancelled = false;
    if (!open || !passkeySupported) {
      return undefined;
    }

    (async () => {
      try {
        const config = await getMfaConfig();
        if (!cancelled) {
          setPasskeyLoginEnabled(config?.passkey_login_enabled === true);
        }
      } catch {
        if (!cancelled) {
          setPasskeyLoginEnabled(false);
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [open, passkeySupported]);

  useEffect(() => {
    if (!open) return undefined;
    const targetControl = isResetPassword
      ? resetEmailInputRef.current
      : isMfa
        ? mfaCodeInputRef.current
        : isLogin
          ? loginInputRef.current
          : isSignup
            ? signupEmailInputRef.current
            : null;
    if (!targetControl) return undefined;

    const frameId = requestAnimationFrame(() => {
      targetControl.focus();
    });

    return () => cancelAnimationFrame(frameId);
  }, [isLogin, isMfa, isResetPassword, isSignup, open]);

  const emailOk = (s) => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(s);

  function validateLogin() {
    if (!login.trim()) return "Укажите email.";
    if (!password) return "Введите пароль.";
    return null;
  }

  function validateSignup() {
    if (!suEmail.trim()) return "Укажите email.";
    if (!emailOk(suEmail)) return "Неверный формат email.";
    if (!suPassword) return "Введите пароль.";
    if (suPassword.length < 8) return "Минимальная длина пароля — 8 символов.";
    if (suPassword2 !== suPassword) return "Пароли не совпадают.";
    return null;
  }

  async function completeAuthenticatedFlow(successMessage) {
    await finalizeSessionAuthentication();
    const profile = await me();
    announceAuthenticatedSession();
    toaster.add({
      title: "Готово!",
      content: successMessage,
      theme: "success",
    });
    if (needsPersonalization(profile)) {
      toaster.add({
        title: "Нужна персонализация профиля",
        content:
          "Чтобы открыть полный функционал, заполни обязательные поля профиля.",
        theme: "warning",
      });
      close({ notifyParent: !safeSuccessRedirectTo });
      navigate("/account/complete-profile", {
        replace: true,
        state: { next: safeSuccessRedirectTo },
      });
      return;
    }
    if (safeSuccessRedirectTo) {
      resetForms();
      setBusy(false);
      navigate(safeSuccessRedirectTo, { replace: true });
      return;
    }
    close();
  }

  async function onResetRequestSubmit(e) {
    e.preventDefault();
    const trimmedEmail = String(resetEmail || "").trim();
    if (!trimmedEmail) {
      setResetError("Укажите email.");
      return;
    }
    if (!emailOk(trimmedEmail)) {
      setResetError("Неверный формат email.");
      return;
    }

    setBusy(true);
    setResetError("");
    try {
      await requestPasswordReset(trimmedEmail);
      setResetSuccess(passwordResetNotice);
    } catch (ex) {
      setResetError(
        extractErrorMessage(ex, "Не удалось запросить сброс пароля."),
      );
    } finally {
      setBusy(false);
    }
  }

  async function onLoginSubmit(e) {
    e.preventDefault();
    const err = validateLogin();
    if (err) return toaster.add({ title: err, theme: "warning" });
    setBusy(true);
    try {
      const result = await doLogin({ login, password });
      if (result?.status === "pending_mfa") {
        setMfaTypes(Array.isArray(result?.types) ? result.types : []);
        setMfaCode("");
        setMfaError("");
        setMode("mfa");
        return;
      }
      await completeAuthenticatedFlow("Вы вошли в аккаунт.");
    } catch (ex) {
      toaster.add({
        title: extractErrorMessage(ex, "Ошибка входа"),
        theme: "danger",
      });
    } finally {
      setBusy(false);
    }
  }

  async function onPasskeyLogin() {
    setBusy(true);
    try {
      const options = await getWebAuthnRequestOptions("login");
      const credential = await getWebAuthnCredential(options);
      await authenticateWithWebAuthnCredential("login", credential);
      await completeAuthenticatedFlow("Вы вошли с помощью passkey.");
    } catch (ex) {
      toaster.add({
        title: extractErrorMessage(ex, "Не удалось войти через passkey."),
        theme: "danger",
      });
      setBusy(false);
    }
  }

  async function onMfaSubmit(e) {
    e.preventDefault();
    if (!mfaCode.trim()) {
      setMfaError(
        "Введите код из приложения-аутентификатора или recovery code.",
      );
      return;
    }

    setBusy(true);
    setMfaError("");
    try {
      await authenticateMfaCode(mfaCode);
      await completeAuthenticatedFlow("Вход подтверждён.");
    } catch (ex) {
      const message = extractErrorMessage(
        ex,
        "Не удалось подтвердить второй фактор.",
      );
      setMfaError(message);
      toaster.add({
        title: message,
        theme: "danger",
      });
    } finally {
      setBusy(false);
    }
  }

  async function onMfaPasskeyLogin() {
    setBusy(true);
    setMfaError("");
    try {
      const options = await getWebAuthnRequestOptions("authenticate");
      const credential = await getWebAuthnCredential(options);
      await authenticateWithWebAuthnCredential("authenticate", credential);
      await completeAuthenticatedFlow("Вход подтверждён через passkey.");
    } catch (ex) {
      const message = extractErrorMessage(
        ex,
        "Не удалось подтвердить вход через passkey.",
      );
      setMfaError(message);
      toaster.add({
        title: message,
        theme: "danger",
      });
      setBusy(false);
    }
  }

  async function loadSignupProfile() {
    setBusy(true);
    try {
      if (exchangePending) {
        await finalizeSessionAuthentication();
        setExchangePending(false);
      }
      setSignupProfile(await me());
    } catch {
      setSignupProfile(null);
    } finally {
      setBusy(false);
    }
  }

  async function onSignupSubmit(e) {
    e.preventDefault();
    const err = validateSignup();
    if (err) return toaster.add({ title: err, theme: "warning" });
    setBusy(true);
    try {
      await doSignupAndLogin({ email: suEmail.trim(), password: suPassword });
    } catch (ex) {
      setBusy(false);
      if (ex.accountCreated) {
        setExchangePending(true);
        resetForms();
        setMode("created");
        return;
      }
      toaster.add({
        title: extractErrorMessage(ex, "Ошибка регистрации"),
        theme: "danger",
      });
      return;
    }
    resetForms();
    setMode("created");
    await loadSignupProfile();
  }

  function continueSignup() {
    const personalize = needsPersonalization(signupProfile);
    if (personalize) markPostSignupPersonalizationSession();
    announceAuthenticatedSession();
    close({ notifyParent: !safeSuccessRedirectTo });
    if (personalize) {
      const next =
        safeSuccessRedirectTo ||
        location.pathname + location.search + location.hash;
      navigate("/account/complete-registration", {
        replace: true,
        state: { next },
      });
    } else if (safeSuccessRedirectTo) {
      navigate(safeSuccessRedirectTo, { replace: true });
    }
  }

  return (
    <Modal
      open={open}
      onClose={created && signupProfile ? continueSignup : close}
      aria-labelledby="auth-modal-title"
      disableBodyScrollLock
      style={{
        "--g-modal-width": "min(520px, calc(100vw - 32px))",
        "--g-modal-margin": "16px",
        "--g-modal-border-radius": "12px",
      }}
    >
      <div className={styles.shell}>
        <div className={styles.header}>
          <img src="/img/logo-mini.svg" alt="" />
          <div>
            <span className={styles.kicker}>Аккаунт ITMOcraft</span>
            <h3 id="auth-modal-title" className={styles.title}>
              {title}
            </h3>
            <p className={styles.subtitle}>{subtitle}</p>
          </div>
        </div>

        {created ? (
          <div className={styles.form} aria-live="polite">
            {busy ? (
              <p>Загружаем профиль…</p>
            ) : signupProfile ? (
              <>
                <p className={styles.copy}>
                  {signupProfile.email_verified
                    ? "Почта подтверждена."
                    : deliveryMessage(signupProfile.email_delivery, true)}
                </p>
                <Button view="action" size="l" onClick={continueSignup}>
                  Продолжить
                </Button>
              </>
            ) : (
              <>
                <p className={styles.error}>
                  Не удалось загрузить профиль. Повторять регистрацию не нужно.
                </p>
                <Button view="action" size="l" onClick={loadSignupProfile}>
                  Загрузить профиль снова
                </Button>
              </>
            )}
          </div>
        ) : isLogin ? (
          <form onSubmit={onLoginSubmit} className={styles.form}>
            <div className={styles.field}>
              <span className={styles.label}>Email</span>
              <TextInput
                size="l"
                value={login}
                onUpdate={setLogin}
                name="joutak__login"
                autoComplete="username"
                controlRef={loginInputRef}
                disabled={busy}
                controlProps={{ "aria-label": "Email" }}
              />
            </div>
            <div className={styles.field}>
              <span className={styles.label}>Пароль</span>
              <TextInput
                size="l"
                type="password"
                value={password}
                onUpdate={setPassword}
                name="joutak__password"
                autoComplete="current-password"
                disabled={busy}
                controlProps={{ "aria-label": "Пароль" }}
              />
            </div>
            <Button
              view="action"
              size="l"
              loading={busy}
              width="max"
              type="submit"
            >
              Войти
            </Button>

            {passkeySupported && passkeyLoginEnabled ? (
              <Button
                view="outlined"
                size="l"
                width="max"
                type="button"
                loading={busy}
                onClick={onPasskeyLogin}
              >
                Войти с помощью passkey
              </Button>
            ) : null}

            <Button
              view="outlined"
              size="l"
              width="max"
              onClick={() => setMode("signup")}
            >
              Нет аккаунта? Зарегистрируйтесь
            </Button>

            <Button
              view="flat"
              size="l"
              width="max"
              type="button"
              onClick={() => {
                setResetError("");
                setResetSuccess("");
                setResetEmail("");
                setMode("reset-password");
              }}
            >
              Забыли пароль?
            </Button>

            <div className={styles.closeRow}>
              <Button view="flat" onClick={close}>
                Закрыть
              </Button>
            </div>
          </form>
        ) : isMfa ? (
          <form onSubmit={onMfaSubmit} className={styles.form}>
            <p className={styles.copy}>
              Пароль принят. Подтвердите вход кодом из
              приложения-аутентификатора, recovery code
              {mfaTypes.includes("webauthn") ? " или passkey" : ""}.
            </p>

            <div className={styles.field}>
              <span className={styles.label}>Код подтверждения</span>
              <TextInput
                size="l"
                value={mfaCode}
                onUpdate={setMfaCode}
                name="joutak__mfa_code"
                autoComplete="one-time-code"
                controlRef={mfaCodeInputRef}
                disabled={busy}
                controlProps={{ "aria-label": "Код подтверждения" }}
              />
            </div>

            {mfaError ? <p className={styles.error}>{mfaError}</p> : null}

            <Button
              view="action"
              size="l"
              loading={busy}
              width="max"
              type="submit"
            >
              Подтвердить вход
            </Button>

            {passkeySupported && mfaTypes.includes("webauthn") ? (
              <Button
                view="outlined"
                size="l"
                width="max"
                type="button"
                loading={busy}
                onClick={onMfaPasskeyLogin}
              >
                Использовать passkey
              </Button>
            ) : null}

            <Button
              view="flat"
              size="l"
              width="max"
              type="button"
              disabled={busy}
              onClick={() => {
                setMode("login");
                setMfaCode("");
                setMfaError("");
              }}
            >
              Назад ко входу
            </Button>

            <div className={styles.closeRow}>
              <Button view="flat" onClick={close}>
                Закрыть
              </Button>
            </div>
          </form>
        ) : isResetPassword ? (
          <div className={styles.form}>
            <p className={styles.copy}>
              Укажите email, и мы отправим письмо со ссылкой для сброса пароля.
            </p>

            {resetSuccess ? (
              <>
                <p className={styles.success}>{resetSuccess}</p>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  <Button view="action" onClick={() => setMode("login")}>
                    Вернуться ко входу
                  </Button>
                  <Button
                    view="outlined"
                    type="button"
                    onClick={() => {
                      setResetSuccess("");
                      setResetError("");
                    }}
                  >
                    Отправить ещё раз
                  </Button>
                </div>
              </>
            ) : (
              <form onSubmit={onResetRequestSubmit} className={styles.form}>
                <div className={styles.field}>
                  <span className={styles.label}>Email</span>
                  <TextInput
                    size="l"
                    type="email"
                    value={resetEmail}
                    onUpdate={setResetEmail}
                    autoComplete="email"
                    controlRef={resetEmailInputRef}
                    disabled={busy}
                    controlProps={{ "aria-label": "Email" }}
                  />
                </div>
                {resetError ? (
                  <p className={styles.error}>{resetError}</p>
                ) : null}
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  <Button view="action" type="submit" loading={busy}>
                    Отправить письмо
                  </Button>
                  <Button
                    view="outlined"
                    type="button"
                    onClick={() => {
                      setResetError("");
                      setMode("login");
                    }}
                  >
                    Назад ко входу
                  </Button>
                </div>
              </form>
            )}

            <div className={styles.closeRow}>
              <Button view="flat" onClick={close}>
                Закрыть
              </Button>
            </div>
          </div>
        ) : (
          <form onSubmit={onSignupSubmit} className={styles.form}>
            <div className={styles.field}>
              <span className={styles.label}>Email</span>
              <TextInput
                size="l"
                type="email"
                value={suEmail}
                onUpdate={setSuEmail}
                name="joutak__email"
                autoComplete="email"
                controlRef={signupEmailInputRef}
                disabled={busy}
                controlProps={{ "aria-label": "Email" }}
              />
            </div>
            <div className={styles.field}>
              <span className={styles.label}>Пароль</span>
              <TextInput
                size="l"
                type="password"
                value={suPassword}
                onUpdate={setSuPassword}
                name="joutak__password"
                autoComplete="new-password"
                disabled={busy}
                controlProps={{ "aria-label": "Пароль" }}
              />
            </div>
            <div className={styles.field}>
              <span className={styles.label}>Повторите пароль</span>
              <TextInput
                size="l"
                type="password"
                value={suPassword2}
                onUpdate={setSuPassword2}
                name="joutak__password"
                autoComplete="new-password"
                disabled={busy}
                controlProps={{ "aria-label": "Повторите пароль" }}
              />
            </div>
            <Button
              view="action"
              size="l"
              loading={busy}
              width="max"
              type="submit"
            >
              Создать аккаунт
            </Button>
            <Button
              view="outlined"
              size="l"
              width="max"
              onClick={() => setMode("login")}
            >
              У меня уже есть аккаунт
            </Button>
            <div className={styles.closeRow}>
              <Button view="flat" onClick={close}>
                Закрыть
              </Button>
            </div>
          </form>
        )}
      </div>
    </Modal>
  );
}

AuthModal.propTypes = {
  open: PropTypes.bool,
  onClose: PropTypes.func,
  successRedirectTo: PropTypes.string,
};

AuthModalContent.propTypes = AuthModal.propTypes;
