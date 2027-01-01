import { Switch } from "@gravity-ui/uikit";
import PropTypes from "prop-types";
import { useState } from "react";

import { updateDesignPreference } from "../../services/api";
import { PageNotice } from "../ui/PageShell";
import { SectionCard } from "../ui/primitives";

export default function DesignPreferenceCard({ checked, onUpdated }) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  async function save(value) {
    if (saving) return;
    setSaving(true);
    setError("");
    try {
      const result = await updateDesignPreference(value);
      onUpdated({ prefer_legacy_design: result.prefer_legacy_design });
    } catch (err) {
      setError(
        err.response?.status === 403
          ? "Доступ к тестированию изменился. Обнови страницу."
          : "Не удалось сохранить настройку. Попробуй ещё раз.",
      );
    } finally {
      setSaving(false);
    }
  }

  return (
    <SectionCard aria-labelledby="design-title">
      <h3 id="design-title" style={{ margin: 0, fontSize: 18 }}>
        Дизайн сайта
      </h3>
      <Switch
        size="l"
        checked={checked}
        disabled={saving}
        onUpdate={save}
        content="Показывать старый дизайн"
      />
      <p
        aria-live="polite"
        style={{ margin: 0, color: "var(--g-color-text-secondary)" }}
      >
        {saving
          ? "Сохраняем настройку…"
          : checked
            ? "Старый дизайн включён только для твоего аккаунта на всех устройствах. Выключи, чтобы вернуться к дизайну своей группы."
            : "Сейчас дизайн выбирается по правилам группы. Ты можешь посмотреть старую версию, оставаясь в аккаунте."}
      </p>
      {error && <PageNotice tone="danger">{error}</PageNotice>}
    </SectionCard>
  );
}

DesignPreferenceCard.propTypes = {
  checked: PropTypes.bool.isRequired,
  onUpdated: PropTypes.func.isRequired,
};
