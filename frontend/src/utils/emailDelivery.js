export const passwordResetNotice =
  "Если аккаунт с таким email существует, мы поставим письмо со ссылкой для сброса пароля в очередь. Оно может прийти не сразу.";

export function isQueued(delivery) {
  return ["waiting", "retrying"].includes(delivery?.status);
}

export function deliveryMessage(delivery, signup = false) {
  if (delivery?.status === "sent") {
    return "Письмо с подтверждением отправлено. Проверь входящие и папку „Спам“.";
  }
  if (delivery?.status === "error") {
    return "Не удалось отправить письмо. Проверь адрес или попробуй повторить отправку.";
  }
  if (isQueued(delivery)) {
    if (delivery.error_category === "smtp_unavailable") {
      return "Почтовый сервис временно недоступен. Мы отправим письмо после восстановления. Ты можешь продолжить пользоваться сайтом.";
    }
    return signup
      ? "Аккаунт создан. Письмо для подтверждения почты ожидает отправки. Ты можешь подтвердить адрес позже в профиле."
      : "Письмо для подтверждения почты ожидает отправки.";
  }
  if (delivery?.status === "cancelled") return "Отправка письма отменена.";
  return signup ? "Ты можешь подтвердить адрес позже в профиле." : "";
}
