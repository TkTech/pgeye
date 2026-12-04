import { useEffect, useEffectEvent, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { useQueryClient } from '@tanstack/react-query';

import { useAuth } from '@/contexts/AuthContext';
import {
  useBillingCheckout,
  useBillingPortal,
  useBillingRefresh,
  useBillingSummary,
} from '@/lib/generated/billing/billing';
import type { BillingPortalIntent } from '@/lib/generated/models';
import { DefinitionTable } from '@/components/common/DefinitionTable';
import { FormMessage, type Message } from '@/components/common/FormMessage';
import { Spinner } from '@/components/common/Spinner';
import { StatusBadge } from '@/components/common/StatusBadge';
import { errText } from '@/lib/errors';
import { fmtBytes, fmtInt } from '@/lib/format';

function formatUsd(amount: string) {
  return new Intl.NumberFormat(undefined, {
    style: 'currency', currency: 'USD', minimumFractionDigits: 0, maximumFractionDigits: 2,
  }).format(Number(amount));
}

function fmtHistory(minutes: number | null, t: TFunction): string {
  if (minutes === null) return t('org.billing.historyUnlimited');
  return t('org.billing.historyDays', { count: Math.round(minutes / 1440) });
}

type Notice = 'success' | 'cancelled' | 'updated';

export default function OrgBillingPage() {
  const { t } = useTranslation();
  const { pathname, search, hash } = useLocation();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { refetch: refetchAuth } = useAuth();
  const summary = useBillingSummary();
  const checkout = useBillingCheckout();
  const portal = useBillingPortal();
  const refresh = useBillingRefresh();
  const [err, setErr] = useState<Message | null>(null);
  const [checkoutNotice, setCheckoutNotice] = useState<Notice | null>(() => {
    const params = new URLSearchParams(search);
    const value = params.get('checkout');
    if (value === 'success' || value === 'cancelled') return value;
    return params.get('billing') === 'updated' ? 'updated' : null;
  });

  useEffect(() => {
    const params = new URLSearchParams(search);
    if (!params.has('checkout') && !params.has('billing')) return;
    params.delete('checkout');
    params.delete('billing');
    navigate({ pathname, search: params.toString(), hash }, { replace: true });
  }, [pathname, search, hash, navigate]);

  const refreshAfterCheckout = useEffectEvent(() => {
    if (checkoutNotice !== 'success' && checkoutNotice !== 'updated') return;
    refresh
      .mutateAsync()
      .then(async () => {
        await qc.invalidateQueries();
        await refetchAuth();
      })
      .catch(() => {
      });
  });
  useEffect(() => { refreshAfterCheckout(); }, []);

  if (summary.isError) {
    return (
      <FormMessage
        msg={{ kind: 'err', text: errText(summary.error, t('common.loadFailed')) }}
        className="mb-3"
      />
    );
  }
  if (!summary.data) {
    return <Spinner />;
  }

  const data = summary.data;
  const sub = data.subscription;

  const startCheckout = async () => {
    setErr(null);
    try {
      const { url } = await checkout.mutateAsync();
      window.location.assign(url);
    } catch (e) {
      setErr({ kind: 'err', text: errText(e, t('common.actionFailed')) });
    }
  };

  const openPortal = async (intent: BillingPortalIntent = 'manage') => {
    setErr(null);
    try {
      const { url } = await portal.mutateAsync({ params: { intent } });
      window.location.assign(url);
    } catch (e) {
      setErr({ kind: 'err', text: errText(e, t('common.actionFailed')) });
    }
  };

  return (
    <div className="d-flex flex-column gap-4 pg-panel">
      {checkoutNotice ? (
        <div
          className={`alert alert-dismissible mb-0 alert-${checkoutNotice === 'success' ? 'success' : 'info'}`}
        >
          {checkoutNotice === 'success'
            ? t('org.billing.checkoutSuccess')
            : checkoutNotice === 'updated'
              ? t('org.billing.billingUpdated')
              : t('org.billing.checkoutCancelled')}
          <button
            type="button"
            className="btn-close"
            aria-label={t('common.close')}
            onClick={() => setCheckoutNotice(null)}
          />
        </div>
      ) : null}
      <FormMessage msg={err} />

      <div className="card">
        <div className="card-body">
          <DefinitionTable
            caption={t('org.captions.plan')}
            termWidth="33%"
            rows={[
              {
                id: 'plan',
                term: t('org.billing.plan'),
                value: (
                  <StatusBadge tone="primary" className="text-capitalize">
                    {data.plan_name}
                  </StatusBadge>
                ),
              },
              ...(data.plan_ends_at ? [{
                id: 'planEnds',
                term: t('org.billing.planEnds'),
                value: new Date(data.plan_ends_at).toLocaleString(),
              }] : []),
              {
                id: 'targets',
                term: t('org.billing.targets'),
                value:
                  data.max_targets === null
                    ? fmtInt(data.enabled_targets)
                    : t('org.billing.targetsOf', {
                        used: data.enabled_targets,
                        max: data.max_targets,
                      }),
              },
              {
                id: 'tables',
                term: t('org.billing.tablesPerServer'),
                value: data.max_tables === null ? t('org.billing.historyUnlimited') : fmtInt(data.max_tables),
              },
              {
                id: 'dailyData',
                term: t('org.billing.dailyDataPerServer'),
                value: data.daily_wire_bytes === null ? t('org.billing.historyUnlimited') : fmtBytes(data.daily_wire_bytes),
              },
              {
                id: 'history',
                term: t('org.billing.history'),
                value: fmtHistory(data.history_minutes, t),
              },
            ]}
          />
        </div>
      </div>

      {!data.ingest_enabled && (
        <div className="alert alert-warning mb-0">{t('org.billing.ingestPaused')}</div>
      )}
      {!data.configured ? (
        data.plan === 'self_hosted' ? null : <div className="alert alert-info mb-0">{t('org.billing.notConfigured')}</div>
      ) : (
        <>
          {data.can_upgrade && data.checkout_price_usd !== null ? (
            <div className="card">
              <div className="card-body">
                <h2 className="h6 mb-1">{t('org.billing.upgradeTitle')}</h2>
                <p className="text-secondary small mb-3">{t('org.billing.upgradeSubtitle', { price: formatUsd(data.checkout_price_usd), count: data.checkout_quantity })}</p>
                <button
                  type="button"
                  className="btn btn-primary align-self-start"
                  disabled={checkout.isPending}
                  onClick={startCheckout}
                >
                  {checkout.isPending ? t('common.loading') : t('org.billing.checkoutUpgrade')}
                </button>
              </div>
            </div>
          ) : null}

          {sub ? (
            <div className="card">
              <div className="card-body">
                <h2 className="h6 mb-3">{t('org.billing.subscriptionTitle')}</h2>
                <DefinitionTable
                  caption={t('org.captions.subscription')}
                  termWidth="33%"
                  rows={[
                    {
                      id: 'status',
                      term: t('org.billing.status'),
                      value: <span className="text-capitalize">{sub.status}</span>,
                    },
                    {
                      id: 'quantity',
                      term: t('org.billing.quantity'),
                      value: fmtInt(sub.quantity),
                    },
                    {
                      id: 'unitPrice',
                      term: t('org.billing.unitPrice'),
                      value: sub.monthly_price_usd !== null ? formatUsd(sub.monthly_price_usd) : '—',
                    },
                    {
                      id: 'periodEnd',
                      term: t('org.billing.periodEnd'),
                      value: sub.current_period_end
                        ? new Date(sub.current_period_end).toLocaleDateString()
                        : '-',
                    },
                  ]}
                />
                {sub.cancel_at_period_end ? (
                  <div className="alert alert-warning py-2 mt-3 mb-0">
                    {t('org.billing.cancelWarning')}
                  </div>
                ) : null}
                <div className="d-flex flex-wrap gap-2 mt-3">
                  <button
                    type="button"
                    className="btn btn-outline-secondary"
                    disabled={portal.isPending}
                    onClick={() => openPortal('manage')}
                  >
                    {portal.isPending ? t('common.loading') : t('org.billing.managePortal')}
                  </button>
                  {data.billed_per_server && !sub.cancel_at_period_end ? (
                    <button
                      type="button"
                      className="btn btn-outline-danger"
                      disabled={portal.isPending}
                      onClick={() => openPortal('cancel')}
                    >
                      {t('org.billing.cancelAutoRenew')}
                    </button>
                  ) : null}
                </div>
              </div>
            </div>
          ) : null}
        </>
      )}

      <div className="card">
        <div className="card-body">
          <h2 className="h6 mb-3">{t('org.billing.usageTitle')}</h2>
          {data.usage.length === 0 ? (
            <p className="text-secondary small mb-0">{t('org.billing.usageEmpty')}</p>
          ) : (
            <table className="table table-sm align-middle mb-0">
              <caption className="visually-hidden">{t('org.captions.usage')}</caption>
              <thead>
                <tr>
                  <th scope="col">{t('org.billing.usageDay')}</th>
                  <th scope="col" className="text-end">
                    {t('org.billing.usageBytes')}
                  </th>
                  <th scope="col" className="text-end">
                    {t('org.billing.usageRelations')}
                  </th>
                </tr>
              </thead>
              <tbody>
                {data.usage.map((u) => (
                  <tr key={u.day}>
                    <th scope="row" className="fw-normal">
                      {new Date(u.day).toLocaleDateString(undefined, {
                        month: 'short',
                        day: 'numeric',
                        timeZone: 'UTC',
                      })}
                    </th>
                    <td className="text-end">{fmtBytes(u.wire_bytes)}</td>
                    <td className="text-end">{fmtInt(u.relation_count)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
}
