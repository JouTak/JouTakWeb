import { useEffect, useEffectEvent } from "react";

const channelName = "joutak:email-confirmed";

// The link may open in a tab without the original session. Only signal
// invalidation across tabs; each tab reads its own account from the API.
export function notifyEmailConfirmed() {
  if (!window.BroadcastChannel) return;
  const channel = new BroadcastChannel(channelName);
  channel.postMessage("refresh");
  channel.close();
}

export function useEmailRefresh(refresh, enabled = true) {
  const onRefresh = useEffectEvent(refresh);
  useEffect(() => {
    if (!enabled) return;
    const channel = window.BroadcastChannel
      ? new BroadcastChannel(channelName)
      : null;
    const reload = () => onRefresh();
    if (channel) channel.onmessage = reload;
    window.addEventListener("focus", reload);
    return () => {
      channel?.close();
      window.removeEventListener("focus", reload);
    };
  }, [enabled]);
}
