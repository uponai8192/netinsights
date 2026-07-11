/**
 * NetInsights — Call History page.
 *
 * Live Call Detail Records (CDRs) for a NetSapiens domain over a
 * date-range with an optional type filter. CDR field sets vary by
 * platform, so the table renders a best-effort set of common columns
 * (falling back to any keys present) and shows the raw row on demand.
 */

import { useQuery } from '@tanstack/react-query';
import { AlertCircle, Search } from 'lucide-react';
import { useMemo, useState } from 'react';

import {
  type CallHistoryRecord,
  type CdrType,
  listCallHistory,
} from '../api/officeManager';
import { useAuth } from '../auth/useAuth';
import { OfficePicker } from '../components/OfficePicker';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import { Button } from '../components/ui/button';
import { Card, CardContent } from '../components/ui/card';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '../components/ui/select';
import { Skeleton } from '../components/ui/skeleton';

const CDR_TYPES: CdrType[] = ['Inbound', 'Outbound', 'On-net', 'Off-net', 'Missed', 'Received'];

// Common CDR field names to prefer as table columns when present. CDR
// shapes vary across NetSapiens platforms; unknown shapes fall back to
// the first few keys of the first row.
const PREFERRED_COLUMNS = [
  'time-start',
  'orig-from-uri',
  'orig-to-uri',
  'term-to-uri',
  'duration',
  'time-release',
  'type',
];

function toLocalInputValue(d: Date): string {
  // datetime-local wants "YYYY-MM-DDTHH:mm" in local time.
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function toRfc3339Utc(localValue: string): string {
  // Interpret the datetime-local value as local time, convert to UTC Z.
  return new Date(localValue).toISOString().replace(/\.\d{3}Z$/, 'Z');
}

export function CallHistoryPage() {
  const { getAccessTokenSilently } = useAuth();
  const [credentialId, setCredentialId] = useState('');
  const [domain, setDomain] = useState('');

  const now = useMemo(() => new Date(), []);
  const dayAgo = useMemo(() => new Date(Date.now() - 24 * 60 * 60 * 1000), []);
  const [start, setStart] = useState(toLocalInputValue(dayAgo));
  const [end, setEnd] = useState(toLocalInputValue(now));
  const [type, setType] = useState<CdrType | 'all'>('all');
  const [limit, setLimit] = useState('100');

  // Applied filters — only bumped on Search so the query key is stable
  // while the operator edits inputs.
  const [applied, setApplied] = useState<{
    start: string;
    end: string;
    type: CdrType | 'all';
    limit: number;
  } | null>(null);

  const enabled = Boolean(credentialId && domain.trim() && applied);

  const cdrQuery = useQuery<CallHistoryRecord[], Error>({
    queryKey: ['office-call-history', credentialId, domain, applied],
    queryFn: () =>
      listCallHistory(getAccessTokenSilently, credentialId, domain.trim(), {
        datetimeStart: toRfc3339Utc(applied!.start),
        datetimeEnd: toRfc3339Utc(applied!.end),
        type: applied!.type === 'all' ? null : applied!.type,
        limit: applied!.limit,
      }),
    enabled,
  });

  const columns = useMemo(() => {
    const rows = cdrQuery.data ?? [];
    if (rows.length === 0) return [];
    const first = rows[0];
    const present = PREFERRED_COLUMNS.filter((c) => c in first);
    if (present.length > 0) return present;
    return Object.keys(first).slice(0, 7);
  }, [cdrQuery.data]);

  const handleSearch = () => {
    const n = Number(limit.trim() || '100');
    setApplied({
      start,
      end,
      type,
      limit: Number.isFinite(n) ? Math.max(1, Math.min(n, 1000)) : 100,
    });
  };

  const pickerReady = Boolean(credentialId && domain.trim());

  return (
    <div className="mx-auto max-w-6xl">
      <h1 className="text-3xl font-bold tracking-tight">Call history</h1>
      <p className="text-muted-foreground mt-2">
        Live call detail records for a NetSapiens domain over a date range.
      </p>

      <OfficePicker
        credentialId={credentialId}
        domain={domain}
        onCredentialChange={setCredentialId}
        onDomainChange={setDomain}
      />

      {pickerReady && (
        <Card className="mt-6">
          <CardContent className="grid gap-4 p-5 sm:grid-cols-2 lg:grid-cols-4">
            <div>
              <Label htmlFor="cdr-start">Start</Label>
              <Input
                id="cdr-start"
                type="datetime-local"
                className="mt-1"
                value={start}
                onChange={(e) => setStart(e.target.value)}
              />
            </div>
            <div>
              <Label htmlFor="cdr-end">End</Label>
              <Input
                id="cdr-end"
                type="datetime-local"
                className="mt-1"
                value={end}
                onChange={(e) => setEnd(e.target.value)}
              />
            </div>
            <div>
              <Label htmlFor="cdr-type">Type</Label>
              <Select value={type} onValueChange={(v) => setType(v as CdrType | 'all')}>
                <SelectTrigger id="cdr-type" className="mt-1">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="all">All</SelectItem>
                  {CDR_TYPES.map((t) => (
                    <SelectItem key={t} value={t}>
                      {t}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div>
              <Label htmlFor="cdr-limit">Limit</Label>
              <Input
                id="cdr-limit"
                inputMode="numeric"
                className="mt-1"
                value={limit}
                onChange={(e) => setLimit(e.target.value)}
              />
            </div>
            <div className="sm:col-span-2 lg:col-span-4">
              <Button onClick={handleSearch}>
                <Search className="mr-1 h-4 w-4" />
                Search
              </Button>
            </div>
          </CardContent>
        </Card>
      )}

      {enabled && (
        <div className="mt-6">
          {cdrQuery.isLoading && (
            <Card>
              <CardContent className="space-y-2 p-4">
                {[0, 1, 2, 3, 4].map((i) => (
                  <Skeleton key={i} className="h-6 w-full" />
                ))}
              </CardContent>
            </Card>
          )}
          {cdrQuery.isError && (
            <Alert variant="destructive">
              <AlertCircle />
              <AlertTitle>Couldn't load call history</AlertTitle>
              <AlertDescription className="font-mono text-xs">
                {cdrQuery.error.message}
              </AlertDescription>
            </Alert>
          )}
          {cdrQuery.data && cdrQuery.data.length === 0 && (
            <Card>
              <CardContent className="p-8 text-center">
                <p className="text-muted-foreground text-sm">
                  No calls in this range for the selected filters.
                </p>
              </CardContent>
            </Card>
          )}
          {cdrQuery.data && cdrQuery.data.length > 0 && (
            <Card>
              <CardContent className="overflow-x-auto p-0">
                <table className="w-full text-sm">
                  <thead className="text-muted-foreground border-b text-left">
                    <tr>
                      {columns.map((c) => (
                        <th key={c} className="p-3 font-medium whitespace-nowrap">
                          {c}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {cdrQuery.data.map((row, idx) => (
                      <tr key={idx} className="border-b last:border-0">
                        {columns.map((c) => (
                          <td key={c} className="p-3 whitespace-nowrap">
                            {formatCell(row[c])}
                          </td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </CardContent>
            </Card>
          )}
        </div>
      )}
    </div>
  );
}

function formatCell(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}
