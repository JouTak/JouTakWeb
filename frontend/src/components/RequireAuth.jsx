import { Button } from "@gravity-ui/uikit";
import PropTypes from "prop-types";
import { useEffect, useState } from "react";
import { Navigate, useLocation } from "react-router-dom";

import { hasStoredAuth, me, readStoredTokens } from "../services/api";
import { LoadingPage, StatePage } from "./ui/PageShell.jsx";

export default function RequireAuth({ children }) {
  const location = useLocation();
  const [status, setStatus] = useState("checking");

  const [revision, setRevision] = useState(0);

  useEffect(() => {
    let cancelled = false;

    async function verify() {
      if (!hasStoredAuth() || readStoredTokens()?.pending_mfa) {
        if (!cancelled) setStatus("denied");
        return;
      }
      try {
        await me();
        if (!cancelled) setStatus("ok");
      } catch (error) {
        if (cancelled) return;
        const expired = [401, 410].includes(error?.response?.status);
        setStatus(expired ? "denied" : "failed");
      }
    }

    verify();
    return () => {
      cancelled = true;
    };
  }, [revision]);

  if (status === "ok") {
    return children;
  }

  if (status === "checking") {
    return <LoadingPage description="Проверяем защищённую сессию аккаунта" />;
  }

  if (status === "failed") {
    return (
      <StatePage
        title="Не удалось загрузить профиль"
        description="Проверь подключение и попробуй ещё раз."
        actions={
          <Button
            view="action"
            onClick={() => {
              setStatus("checking");
              setRevision((value) => value + 1);
            }}
          >
            Загрузить профиль снова
          </Button>
        }
      />
    );
  }

  const next = `${location.pathname}${location.search}${location.hash}`;
  const params = new URLSearchParams({
    reason: "auth_required",
    next,
  });

  return <Navigate to={`/session-expired?${params.toString()}`} replace />;
}

RequireAuth.propTypes = {
  children: PropTypes.node.isRequired,
};
