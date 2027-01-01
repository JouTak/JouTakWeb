import { useEffect, useState } from "react";

const date = new Intl.DateTimeFormat("ru-RU", {
  dateStyle: "short",
  timeStyle: "short",
});

export function formatTime(value) {
  return date.format(new Date(value));
}

export function useExpired(deadline) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!deadline) return;
    const timeout = setTimeout(
      () => setNow(Date.now()),
      Math.max(0, Date.parse(deadline) - Date.now()) + 1,
    );
    return () => clearTimeout(timeout);
  }, [deadline]);
  return !!deadline && Date.parse(deadline) <= now;
}
