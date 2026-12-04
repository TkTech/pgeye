import { useMemo, useState } from 'react';
import { Trans, useTranslation } from 'react-i18next';
import { Download } from 'lucide-react';

import { CopyButton } from '@/components/common/CopyButton';

type Arch = 'x86_64' | 'aarch64';

const BINARIES = {
  x86_64: {
    path: '/static/agents/linux-x86_64/pgeye-agent',
    labelKey: 'targets.agentDownload.x86_64',
  },
  aarch64: {
    path: '/static/agents/linux-aarch64/pgeye-agent',
    labelKey: 'targets.agentDownload.aarch64',
  },
} as const satisfies Record<Arch, { path: string; labelKey: string }>;

function detectArch(): Arch {
  if (typeof navigator === 'undefined') return 'x86_64';
  const ua = navigator.userAgent.toLowerCase();
  if (ua.includes('aarch64') || ua.includes('arm64')) return 'aarch64';
  return 'x86_64';
}

export function AgentDownloads() {
  const { t } = useTranslation();
  const [arch, setArch] = useState<Arch>(detectArch);

  const url = useMemo(
    () => `${window.location.origin}${BINARIES[arch].path}`,
    [arch],
  );
  const installCmd = `curl -sSLO ${url} && chmod +x pgeye-agent`;

  return (
    <div className="d-flex flex-column gap-3">
      <p className="mb-0">
        <Trans
          i18nKey="targets.agentDownload.subtitle"
          components={{ sourceLink: <a href="https://github.com/TkTech/pgeye/tree/main/agent" /> }}
        />
      </p>

      <div className="btn-group" role="group" aria-label={t('targets.agentDownload.archLabel')}>
        {(Object.keys(BINARIES) as Arch[]).map((a) => (
          <button
            key={a}
            type="button"
            className={`btn btn-sm ${arch === a ? 'btn-primary' : 'btn-outline-secondary'}`}
            onClick={() => setArch(a)}
          >
            {t(BINARIES[a].labelKey)}
          </button>
        ))}
      </div>

      <div>
        <a
          href={BINARIES[arch].path}
          download="pgeye-agent"
          className="btn btn-primary d-inline-flex align-items-center gap-2"
        >
          <Download size={16} />
          {t('targets.agentDownload.downloadBtn')} · {t(BINARIES[arch].labelKey)}
        </a>
      </div>

      <div>
        <label className="form-label small mb-1">
          {t('targets.agentDownload.installLabel')}
        </label>
        <div className="d-flex gap-2 align-items-center">
          <code className="flex-grow-1 text-break small">{installCmd}</code>
          <CopyButton text={installCmd} />
        </div>
      </div>
    </div>
  );
}
