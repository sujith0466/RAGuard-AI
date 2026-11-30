import React, { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useAuthStore } from '@/stores/authStore';
import { useWorkspaceStore } from '@/stores/workspaceStore';
import { Building2, Sparkles, ArrowLeft, Loader2, AlertCircle } from 'lucide-react';

export const CreateWorkspace: React.FC = () => {
  const navigate = useNavigate();
  const { createWorkspace, currentWorkspace, isLoading, error, clearError } = useWorkspaceStore();
  const user = useAuthStore((s) => s.user);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [clientError, setClientError] = useState<string | null>(null);

  const hasActiveWorkspace = !!(currentWorkspace?.id || user?.tenant_id);
  const backTarget = hasActiveWorkspace ? '/dashboard' : '/onboarding';
  const backLabel = hasActiveWorkspace ? 'Back to Dashboard' : 'Back to Onboarding';
  const ownerDisplayName =
    user?.display_name ||
    user?.full_name ||
    user?.username ||
    user?.email?.split('@')[0] ||
    'Authenticated User';

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setClientError(null);
    clearError();

    const trimmedName = name.trim();
    if (!trimmedName) {
      setClientError('Workspace name is required.');
      return;
    }

    if (trimmedName.length < 2) {
      setClientError('Workspace name must be at least 2 characters long.');
      return;
    }

    if (trimmedName.length > 100) {
      setClientError('Workspace name cannot exceed 100 characters.');
      return;
    }

    // Double-submit protection
    if (isSubmitting || isLoading) return;

    try {
      setIsSubmitting(true);
      await createWorkspace(trimmedName, description.trim() || undefined);
      // Active workspace session context is authoritatively established by createWorkspace -> switchWorkspace
      navigate('/dashboard', { replace: true });
    } catch {
      // Error is stored in workspaceStore and rendered below
    } finally {
      setIsSubmitting(false);
    }
  };

  const activeError = clientError || error;

  return (
    <div className="min-h-screen bg-background flex flex-col justify-center items-center py-12 px-4 sm:px-6 lg:px-8 text-foreground selection:bg-primary/30 selection:text-primary transition-colors">
      <div className="sm:mx-auto sm:w-full sm:max-w-md">
        <button
          type="button"
          onClick={() => navigate(backTarget)}
          className="inline-flex items-center text-xs font-medium text-muted-foreground hover:text-foreground transition-colors mb-6 group"
        >
          <ArrowLeft aria-hidden="true" className="h-4 w-4 mr-1.5 transition-transform group-hover:-translate-x-1" />
          {backLabel}
        </button>

        <div className="flex justify-center mb-4">
          <div className="h-14 w-14 rounded-2xl bg-primary/10 border border-primary/20 flex items-center justify-center text-primary shadow-xs">
            <Building2 aria-hidden="true" className="h-7 w-7" />
          </div>
        </div>

        <h1 className="text-center text-2xl sm:text-3xl font-extrabold text-foreground tracking-tight">
          Create a New Workspace
        </h1>
        <p className="mt-2 text-center text-xs sm:text-sm text-muted-foreground">
          Set up an isolated multi-tenant organization for your knowledge, documents, and AI assistants.
        </p>
      </div>

      <div className="mt-8 sm:mx-auto sm:w-full sm:max-w-md">
        <div className="bg-surface border border-border py-8 px-6 shadow-2xl rounded-2xl sm:px-10 backdrop-blur-xl">
          <form className="space-y-6" onSubmit={handleSubmit}>
            {/* Authenticated Identity Attribution (Read-Only) */}
            <div className="p-3.5 rounded-xl bg-surface-elevated/80 border border-border-subtle flex items-center justify-between text-xs" data-testid="authenticated-identity-badge">
              <div className="text-muted-foreground">
                <span className="block text-[10px] font-semibold uppercase tracking-wider text-muted-foreground/80">Workspace Owner Identity</span>
                <span className="font-medium text-foreground">{ownerDisplayName}</span>
                <span className="text-muted-foreground ml-1.5 font-mono text-[11px]">({user?.email || 'unknown@domain.com'})</span>
              </div>
              <div className="px-2 py-0.5 rounded text-[11px] font-mono font-semibold bg-primary/10 border border-primary/20 text-primary">
                OWNER
              </div>
            </div>

            {activeError && (
              <div
                id="workspace-create-error"
                role="alert"
                aria-live="assertive"
                className="p-4 rounded-xl bg-destructive/10 border border-destructive/30 flex items-start space-x-3 text-destructive"
              >
                <AlertCircle aria-hidden="true" className="h-5 w-5 text-destructive shrink-0 mt-0.5" />
                <div className="text-xs leading-relaxed">{activeError}</div>
              </div>
            )}

            <div>
              <label htmlFor="workspace-name" className="block text-xs font-medium uppercase tracking-wider text-foreground/80">
                Workspace Name <span className="text-primary">*</span>
              </label>
              <div className="mt-2">
                <input
                  id="workspace-name"
                  name="name"
                  type="text"
                  required
                  aria-required="true"
                  aria-invalid={!!activeError}
                  aria-describedby={activeError ? 'workspace-create-error workspace-name-hint' : 'workspace-name-hint'}
                  maxLength={100}
                  value={name}
                  onChange={(e) => {
                    setName(e.target.value);
                    if (activeError) {
                      setClientError(null);
                      clearError();
                    }
                  }}
                  className="block w-full px-3.5 py-2.5 bg-background border border-border rounded-xl text-foreground placeholder:text-muted-foreground focus:outline-none focus:ring-2 focus:ring-primary focus:border-primary text-sm transition-all"
                  placeholder="e.g. Acme Research Lab"
                  disabled={isLoading || isSubmitting}
                />
              </div>
              <p id="workspace-name-hint" className="mt-1.5 text-xs text-muted-foreground">
                A public display name for your organization or team.
              </p>
            </div>

            <div>
              <label htmlFor="workspace-description" className="block text-xs font-medium uppercase tracking-wider text-foreground/80">
                Description <span className="text-muted-foreground font-normal lowercase">(optional)</span>
              </label>
              <div className="mt-2">
                <textarea
                  id="workspace-description"
                  name="description"
                  rows={3}
                  maxLength={1000}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  className="block w-full px-3.5 py-2.5 bg-background border border-border rounded-xl text-foreground placeholder:text-muted-foreground focus:outline-none focus:ring-2 focus:ring-primary focus:border-primary text-sm transition-all resize-none"
                  placeholder="Brief description of this workspace's purpose..."
                  disabled={isLoading || isSubmitting}
                />
              </div>
            </div>

            <div>
              <button
                type="submit"
                aria-busy={isLoading || isSubmitting}
                disabled={isLoading || isSubmitting || !name.trim()}
                className="w-full flex justify-center items-center py-2.5 px-4 border border-transparent rounded-xl shadow-lg text-sm font-semibold text-primary-foreground bg-primary hover:bg-primary-hover focus:outline-none focus:ring-2 focus:ring-offset-2 focus:ring-offset-surface focus:ring-primary disabled:opacity-50 disabled:cursor-not-allowed transition-all"
              >
                {isLoading || isSubmitting ? (
                  <span className="flex items-center space-x-2">
                    <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" />
                    <span>Creating & Provisioning...</span>
                  </span>
                ) : (
                  <span className="flex items-center space-x-2">
                    <Sparkles aria-hidden="true" className="h-4 w-4" />
                    <span>Create Workspace</span>
                  </span>
                )}
              </button>
            </div>
          </form>
        </div>
      </div>
    </div>
  );
};
