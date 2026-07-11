import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertCircle, Save } from 'lucide-react';
import { useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';

import {
  type DomainMapping,
  DomainMappingApiError,
  type DomainMappingCreate,
  type DomainMappingUpdate,
  type PostscriptStrategy,
  createMapping,
  getMappingById,
  updateMapping,
} from '../api/domainMappings';
import { useAuth } from '../auth/useAuth';
import { FieldHelp } from '../components/FieldHelp';
import { FormCallout } from '../components/FormCallout';
import { FormError } from '../components/FormError';
import { Alert, AlertDescription, AlertTitle } from '../components/ui/alert';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { RadioGroup, RadioGroupItem } from '../components/ui/radio-group';
import { Skeleton } from '../components/ui/skeleton';
import { Textarea } from '../components/ui/textarea';
import { cn } from '../lib/cn';

import type { MappingBannerState } from './MappingsPage';

const UNUSUAL_DOMAIN_CHARS = /[^a-zA-Z0-9.-]/;

export function MappingFormPage() {
  const { id } = useParams<{ id?: string }>();
  const isEdit = Boolean(id);
  const { getAccessTokenSilently } = useAuth();
  const queryClient = useQueryClient();
  const navigate = useNavigate();

  const editQuery = useQuery<DomainMapping, DomainMappingApiError>({
    queryKey: ['mapping', id],
    queryFn: () => getMappingById(getAccessTokenSilently, id!),
    enabled: isEdit,
  });

  // Edited state is null until the user starts typing; the effective value
  // derives from (edited ?? loaded ?? default). Same nullable-edited pattern
  // as Phase 1.4d SettingsPage, generalized across seven fields.
  const [editedSource, setEditedSource] = useState<string | null>(null);
  const [editedDest, setEditedDest] = useState<string | null>(null);
  const [editedSame, setEditedSame] = useState<boolean | null>(null);
  const [editedStrategy, setEditedStrategy] = useState<PostscriptStrategy | null>(null);
  const [editedSrcPS, setEditedSrcPS] = useState<string | null>(null);
  const [editedDstPS, setEditedDstPS] = useState<string | null>(null);
  const [editedNotes, setEditedNotes] = useState<string | null>(null);

  const loaded = editQuery.data;

  // Defaults for create mode are: same_domain_name=true, postscript=keep.
  const effectiveSource = editedSource ?? loaded?.source_domain ?? '';
  const effectiveDest = editedDest ?? loaded?.destination_domain ?? '';
  const effectiveSame = editedSame ?? loaded?.same_domain_name ?? true;
  const effectiveStrategy: PostscriptStrategy =
    editedStrategy ?? loaded?.postscript_strategy ?? 'keep';
  const effectiveSrcPS = editedSrcPS ?? loaded?.source_postscript ?? '';
  const effectiveDstPS = editedDstPS ?? loaded?.destination_postscript ?? '';
  const effectiveNotes = editedNotes ?? loaded?.notes ?? '';

  const sourceWarning = effectiveSource.length > 0 && UNUSUAL_DOMAIN_CHARS.test(effectiveSource);
  const destWarning =
    !effectiveSame && effectiveDest.length > 0 && UNUSUAL_DOMAIN_CHARS.test(effectiveDest);

  const overrideMissingDest =
    effectiveStrategy === 'override' && effectiveDstPS.trim().length === 0;

  const formValid =
    effectiveSource.trim().length > 0 &&
    (effectiveSame || effectiveDest.trim().length > 0) &&
    !overrideMissingDest;

  const createMut = useMutation<DomainMapping, DomainMappingApiError, DomainMappingCreate>({
    mutationFn: (body) => createMapping(getAccessTokenSilently, body),
    onSuccess: (mapping) => {
      void queryClient.invalidateQueries({ queryKey: ['mappings'] });
      const bannerState: MappingBannerState = {
        kind: 'create-success',
        sourceDomain: mapping.source_domain,
      };
      navigate('/mappings', { state: { bannerState }, replace: true });
    },
  });

  const updateMut = useMutation<DomainMapping, DomainMappingApiError, DomainMappingUpdate>({
    mutationFn: (updates) => updateMapping(getAccessTokenSilently, id!, updates),
    onSuccess: (mapping) => {
      void queryClient.invalidateQueries({ queryKey: ['mappings'] });
      queryClient.setQueryData(['mapping', id], mapping);
      const bannerState: MappingBannerState = {
        kind: 'update-success',
        sourceDomain: mapping.source_domain,
      };
      navigate('/mappings', { state: { bannerState }, replace: true });
    },
  });

  const apiErrorStatus = createMut.error?.status ?? updateMut.error?.status;
  const apiErrorDetail = createMut.error?.detail ?? updateMut.error?.detail;
  const submitting = createMut.isPending || updateMut.isPending;

  function onSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!formValid) return;

    if (isEdit) {
      const updates: DomainMappingUpdate = {};
      if (editedSource !== null) updates.source_domain = editedSource.trim();
      if (editedDest !== null) updates.destination_domain = editedDest.trim();
      if (editedSame !== null) updates.same_domain_name = editedSame;
      if (editedStrategy !== null) updates.postscript_strategy = editedStrategy;
      if (editedSrcPS !== null) updates.source_postscript = editedSrcPS || null;
      if (editedDstPS !== null) updates.destination_postscript = editedDstPS || null;
      if (editedNotes !== null) updates.notes = editedNotes || null;
      updateMut.mutate(updates);
    } else {
      const body: DomainMappingCreate = {
        source_domain: effectiveSource.trim(),
        destination_domain: effectiveSame ? effectiveSource.trim() : effectiveDest.trim(),
        same_domain_name: effectiveSame,
        postscript_strategy: effectiveStrategy,
        source_postscript: effectiveSrcPS.trim() || null,
        destination_postscript: effectiveDstPS.trim() || null,
        notes: effectiveNotes.trim() || null,
      };
      createMut.mutate(body);
    }
  }

  // Loading / error states render inside the normal AppShell layout (Q10 cleanup
  // — removed the legacy <main className="min-h-dvh bg-zinc-950"> wrapper that
  // would have double-chromed inside AppShell).
  if (isEdit && editQuery.isLoading) {
    return (
      <div className="mx-auto max-w-2xl">
        <h1 className="text-3xl font-bold tracking-tight">Edit mapping</h1>
        <div className="mt-8 space-y-4">
          <Skeleton className="h-4 w-32" />
          <Skeleton className="h-9 w-full" />
          <Skeleton className="h-4 w-48" />
          <Skeleton className="h-9 w-full" />
        </div>
      </div>
    );
  }
  if (isEdit && editQuery.isError) {
    return (
      <div className="mx-auto max-w-2xl">
        <h1 className="text-3xl font-bold tracking-tight">Edit mapping</h1>
        <Alert variant="destructive" className="mt-6">
          <AlertCircle />
          <AlertTitle>Couldn't load mapping</AlertTitle>
          <AlertDescription className="font-mono text-xs">
            {editQuery.error.detail}
          </AlertDescription>
        </Alert>
        <Link
          to="/mappings"
          className="text-muted-foreground hover:text-foreground mt-4 inline-block text-sm"
        >
          ← back to mappings
        </Link>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-2xl">
      <div className="flex items-center justify-between gap-4">
        <h1 className="text-3xl font-bold tracking-tight">
          {isEdit ? 'Edit mapping' : 'Add mapping'}
        </h1>
        <Link to="/mappings" className="text-muted-foreground hover:text-foreground text-sm">
          ← back to mappings
        </Link>
      </div>
      <p className="text-muted-foreground mt-2">
        Configure how the migration tool translates a source domain to a destination domain.
      </p>

      <div className="mt-6">
        <FormCallout
          title="Setting up a domain mapping"
          storageKey="mappings-form-callout-dismissed"
        >
          Example: migrating <code>acme.viirtue.com</code> to <code>acme.uponai-voip.com</code>,
          changing the postscript from <code>.mv</code> to <code>.myvoip</code>. Each mapping
          describes how one source domain translates to its destination.
        </FormCallout>
      </div>

      <form onSubmit={onSubmit} className="bg-card mt-8 space-y-8 rounded-lg border p-6">
        {/* ---------- Section 1: Domain configuration ---------- */}
        <section className="space-y-5">
          <h2 className="border-border border-b pb-2 text-xl font-semibold">
            Domain configuration
          </h2>

          <div>
            <div className="flex items-center gap-2">
              <Label htmlFor="source_domain">
                Source domain <span className="text-destructive">*</span>
              </Label>
              <FieldHelp side="right">
                The domain name on your old (source) NetSapiens platform. Example:{' '}
                <code>acme.viirtue.com</code>.
              </FieldHelp>
            </div>
            <Input
              id="source_domain"
              type="text"
              maxLength={512}
              required
              value={effectiveSource}
              onChange={(e) => setEditedSource(e.target.value)}
              placeholder="acme.viirtue.com"
              className="mt-1"
            />
            <p className="text-muted-foreground mt-1 text-xs">
              The domain name on your old (source) NetSapiens platform.
            </p>
            {sourceWarning && (
              <p className="mt-1 text-xs text-amber-300">
                This domain contains unusual characters — verify spelling.
              </p>
            )}
          </div>

          <fieldset>
            <div className="flex items-center gap-2">
              <legend className="text-sm font-medium">
                Is the destination domain the same as the source?{' '}
                <span className="text-destructive">*</span>
              </legend>
              <FieldHelp side="right">
                Most migrations keep the same domain name on the destination platform. Pick{' '}
                <strong>Yes</strong> if your domain isn't changing.
              </FieldHelp>
            </div>
            <RadioGroup
              value={String(effectiveSame)}
              onValueChange={(v) => setEditedSame(v === 'true')}
              className="mt-2 flex gap-3"
            >
              {(
                [
                  { value: true, label: 'Yes — same name' },
                  { value: false, label: 'No — different name' },
                ] as const
              ).map((opt) => (
                <Label
                  key={String(opt.value)}
                  htmlFor={`same-${String(opt.value)}`}
                  className={cn(
                    'flex-1 cursor-pointer rounded-md border px-3 py-2 text-sm',
                    effectiveSame === opt.value
                      ? 'border-primary bg-primary/10 text-primary'
                      : 'border-input bg-background text-muted-foreground hover:border-muted-foreground',
                  )}
                >
                  <RadioGroupItem
                    id={`same-${String(opt.value)}`}
                    value={String(opt.value)}
                    className="sr-only"
                  />
                  {opt.label}
                </Label>
              ))}
            </RadioGroup>
          </fieldset>

          {!effectiveSame && (
            <div>
              <div className="flex items-center gap-2">
                <Label htmlFor="destination_domain">
                  Destination domain <span className="text-destructive">*</span>
                </Label>
                <FieldHelp side="right">
                  The domain name on your new (destination) NetSapiens platform. Example:{' '}
                  <code>acme.uponai-voip.com</code>.
                </FieldHelp>
              </div>
              <Input
                id="destination_domain"
                type="text"
                maxLength={512}
                required
                value={effectiveDest}
                onChange={(e) => setEditedDest(e.target.value)}
                placeholder="acme.uponai-voip.com"
                className="mt-1"
              />
              <p className="text-muted-foreground mt-1 text-xs">
                The domain name on your new (destination) NetSapiens platform.
              </p>
              {destWarning && (
                <p className="mt-1 text-xs text-amber-300">
                  This domain contains unusual characters — verify spelling.
                </p>
              )}
            </div>
          )}
        </section>

        {/* ---------- Section 2: Postscript handling ---------- */}
        <section className="space-y-5">
          <div className="border-border border-b pb-2">
            <div className="flex items-center gap-2">
              <h2 className="text-xl font-semibold">Postscript handling</h2>
              <FieldHelp side="right">
                Inside NetSapiens, every domain has a short suffix used to scope its internal
                entities — like a namespace. Most migrations keep the same postscript on both
                platforms.
              </FieldHelp>
            </div>
            <p className="text-muted-foreground mt-2 text-sm">
              A postscript is a suffix used internally by NetSapiens to scope entities within a
              domain (for example <code>.mv</code> or <code>.myvoip</code>). Most platforms use the
              same postscript on both source and destination — pick <strong>Keep</strong> if so.
              Pick <strong>Override</strong> only if your postscripts are changing between
              platforms.
            </p>
          </div>

          <fieldset>
            <legend className="text-sm font-medium">
              Postscript strategy <span className="text-destructive">*</span>
            </legend>
            <RadioGroup
              value={effectiveStrategy}
              onValueChange={(v) => setEditedStrategy(v as PostscriptStrategy)}
              className="mt-2 flex gap-3"
            >
              {(
                [
                  { value: 'keep', label: 'Keep — postscript follows' },
                  { value: 'override', label: 'Override — replace postscript' },
                ] as const
              ).map((opt) => (
                <Label
                  key={opt.value}
                  htmlFor={`strategy-${opt.value}`}
                  className={cn(
                    'flex-1 cursor-pointer rounded-md border px-3 py-2 text-sm',
                    effectiveStrategy === opt.value
                      ? 'border-primary bg-primary/10 text-primary'
                      : 'border-input bg-background text-muted-foreground hover:border-muted-foreground',
                  )}
                >
                  <RadioGroupItem
                    id={`strategy-${opt.value}`}
                    value={opt.value}
                    className="sr-only"
                  />
                  {opt.label}
                </Label>
              ))}
            </RadioGroup>
          </fieldset>

          <div>
            <Label htmlFor="source_postscript">
              Source postscript <span className="text-muted-foreground">(optional)</span>
            </Label>
            <Input
              id="source_postscript"
              type="text"
              maxLength={120}
              value={effectiveSrcPS}
              onChange={(e) => setEditedSrcPS(e.target.value)}
              placeholder=".mv"
              className="mt-1"
            />
            <p className="text-muted-foreground mt-1 text-xs">
              Used when matching entities on the source platform.
            </p>
          </div>

          <div>
            <Label htmlFor="destination_postscript">
              Destination postscript
              {effectiveStrategy === 'override' && <span className="text-destructive ml-1">*</span>}
              {effectiveStrategy === 'keep' && (
                <span className="text-muted-foreground ml-1">(optional)</span>
              )}
            </Label>
            <Input
              id="destination_postscript"
              type="text"
              maxLength={120}
              value={effectiveDstPS}
              onChange={(e) => setEditedDstPS(e.target.value)}
              placeholder=".myvoip"
              className="mt-1"
            />
            <p className="text-muted-foreground mt-1 text-xs">
              Used when creating entities on the destination platform.
            </p>
            {overrideMissingDest && (
              <p className="text-destructive mt-1 text-xs">
                Required when postscript strategy is "Override".
              </p>
            )}
          </div>
        </section>

        {/* ---------- Section 3: Notes ---------- */}
        <section className="space-y-5">
          <h2 className="border-border border-b pb-2 text-xl font-semibold">
            Notes <span className="text-muted-foreground text-base font-normal">(optional)</span>
          </h2>

          <div>
            <Label htmlFor="notes">Notes</Label>
            <Textarea
              id="notes"
              maxLength={2000}
              rows={3}
              value={effectiveNotes}
              onChange={(e) => setEditedNotes(e.target.value)}
              placeholder="Acme Corp primary migration — to be run during the June 2026 maintenance window"
              className="mt-1"
            />
            <p className="text-muted-foreground mt-1 text-xs">
              Free text — use this to label this mapping for your own records.
            </p>
          </div>
        </section>

        {(createMut.isError || updateMut.isError) && (
          <FormError status={apiErrorStatus} detail={apiErrorDetail} />
        )}

        <div className="flex justify-end gap-3">
          <Button asChild variant="outline">
            <Link to="/mappings">Cancel</Link>
          </Button>
          <Button type="submit" variant="contrast" disabled={!formValid || submitting}>
            <Save />
            {submitting ? 'Saving…' : 'Save mapping'}
          </Button>
        </div>
      </form>
    </div>
  );
}
