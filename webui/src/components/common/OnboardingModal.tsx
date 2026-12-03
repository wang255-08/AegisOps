import { useEffect, useId, useRef, useState } from 'react';
import { ArrowRight, Compass, Network, Server, Settings2 } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { onboardingAPI } from '@/api/onboarding';

const setupSteps = [
  { icon: Settings2, key: 'model' },
  { icon: Server, key: 'devices' },
  { icon: Network, key: 'channels' },
] as const;

export default function OnboardingModal({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation('common');
  const navigate = useNavigate();
  const dialog = useRef<HTMLDialogElement>(null);
  const pending = useRef(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const titleId = useId();
  const descriptionId = useId();

  useEffect(() => {
    const panel = dialog.current;
    if (!panel) return;
    if (typeof panel.showModal === 'function') panel.showModal();
    else panel.setAttribute('open', '');
    return () => { panel.close?.(); };
  }, []);

  async function finish(destination?: '/models') {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    setError(false);
    try {
      await onboardingAPI.dismiss();
      onClose();
      if (destination) navigate(destination);
    } catch {
      setError(true);
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  return (
    <dialog
      ref={dialog}
      aria-labelledby={titleId}
      aria-describedby={descriptionId}
      aria-busy={busy}
      onCancel={(event) => { event.preventDefault(); void finish(); }}
      className="m-auto w-[min(34rem,calc(100%-2rem))] max-h-[calc(100dvh-2rem)] overflow-y-auto rounded-2xl border border-ui-border bg-ui-surface p-0 text-ui-text shadow-2xl backdrop:bg-slate-950/55"
    >
      <div className="p-6 sm:p-7">
        <span className="mb-4 inline-flex rounded-xl bg-ui-action/10 p-2.5 text-ui-action" aria-hidden="true"><Compass size={24} /></span>
        <h2 id={titleId} className="text-xl font-semibold">{t('onboarding.title')}</h2>
        <p id={descriptionId} className="mt-2 text-sm leading-relaxed text-ui-secondary">{t('onboarding.description')}</p>
        <ul className="mt-5 space-y-2">
          {setupSteps.map(({ icon: Icon, key }) => (
            <li key={key} className="flex items-start gap-3 rounded-xl border border-ui-border bg-ui-subtle p-3">
              <Icon className="mt-0.5 size-4 shrink-0 text-ui-action" aria-hidden="true" />
              <div>
                <div className="text-sm font-medium">{t(`onboarding.steps.${key}.title`)}</div>
                <p className="mt-1 text-sm leading-relaxed text-ui-secondary">{t(`onboarding.steps.${key}.description`)}</p>
              </div>
            </li>
          ))}
        </ul>
        {error && <p role="alert" className="mt-4 text-sm text-red-700 dark:text-red-300">{t('onboarding.dismissError')}</p>}
        <div className="mt-5 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
          <button type="button" disabled={busy} onClick={() => void finish()} className="rounded-lg border border-ui-border px-4 py-2.5 text-sm hover:bg-ui-hover disabled:opacity-60">
            {t('onboarding.skip')}
          </button>
          <button type="button" disabled={busy} onClick={() => void finish('/models')} className="inline-flex items-center gap-2 justify-center bg-ui-action text-ui-on-action hover:opacity-90 rounded-lg px-4 py-2.5 text-sm font-medium disabled:opacity-60">
            {t('onboarding.openModels')} <ArrowRight size={16} aria-hidden="true" />
          </button>
        </div>
      </div>
    </dialog>
  );
}
