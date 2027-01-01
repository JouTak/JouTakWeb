import { PageNotice } from "../../ui/PageShell";
import styles from "./NextcloudCard.module.css";
import { formatTime, useExpired } from "./time";

function GroupList({ title, names, empty }) {
  return (
    <div>
      <dt>{title}</dt>
      <dd className={styles.tags}>
        {names.length ? (
          [...new Set(names)].map((name) => (
            <span className={styles.tag} key={name}>
              {name}
            </span>
          ))
        ) : (
          <span className={styles.muted}>{empty}</span>
        )}
      </dd>
    </div>
  );
}

const labels = {
  fresh: "Данные актуальны",
  delayed: "Обновление задерживается",
  stale: "Данные устарели",
  authorization_required: "Требуется авторизация",
  unavailable: "Данные недоступны",
};

export default function NextcloudDetails({ account, preview = false }) {
  const expired = useExpired(account.groups_expires_at);
  const status =
    account.status === "fresh" && expired
      ? "stale"
      : account.status === "fresh" && account.sync_delayed
        ? "delayed"
        : account.status;
  const showGroups = preview || status === "fresh" || status === "delayed";
  return (
    <>
      <div className={styles.row}>
        {account.avatar_url && (
          <img
            key={account.avatar_url}
            className={styles.avatar}
            src={account.avatar_url}
            alt=""
            width={48}
            height={48}
            referrerPolicy="no-referrer"
            onError={(event) => {
              event.currentTarget.hidden = true;
            }}
          />
        )}
        <div className={styles.identity}>
          <strong>{account.name || account.username || account.sub}</strong>
          <span className={styles.muted}>
            {account.username && `@${account.username} · `}ID {account.sub}
          </span>
        </div>
        {!preview && (
          <span
            className={`${styles.status} ${status === "fresh" ? styles.fresh : ""}`}
          >
            {labels[status]}
          </span>
        )}
      </div>
      {showGroups && (
        <dl className={styles.groups}>
          <GroupList
            title="Группы Nextcloud"
            names={account.groups}
            empty="Нет групп"
          />
          {!preview && (
            <GroupList
              title="Группы JouTak"
              names={(account.feature_groups ?? []).map((group) => group.name)}
              empty="Нет сопоставлений"
            />
          )}
        </dl>
      )}
      {status === "authorization_required" && (
        <PageNotice tone="warning">
          Чтобы вернуть доступ к группам, войди в тот же аккаунт Nextcloud.
        </PageNotice>
      )}
      {status === "stale" && (
        <PageNotice tone="warning">
          Группы Nextcloud временно не учитываются. Сайт продолжит обновлять
          данные автоматически.
        </PageNotice>
      )}
      {status === "unavailable" && (
        <PageNotice tone="warning">
          Сейчас не удалось прочитать данные привязки.
        </PageNotice>
      )}
      {account.synced_at && (
        <p className={styles.muted}>
          Последняя синхронизация {formatTime(account.synced_at)}
          {showGroups &&
            account.groups_expires_at &&
            ` · Группы действуют до ${formatTime(account.groups_expires_at)}`}
        </p>
      )}
    </>
  );
}
