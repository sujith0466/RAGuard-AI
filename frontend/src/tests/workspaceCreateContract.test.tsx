import { describe, it, expect, beforeEach, vi } from 'vitest';
import { apiClient } from '@/api/client';
import { useAuthStore } from '@/stores/authStore';
import { useWorkspaceStore } from '@/stores/workspaceStore';

vi.mock('@/api/client', () => ({
  apiClient: {
    request: vi.fn(),
  },
}));

describe('P0-1: Workspace Creation API Wrapper Contract (Unmocked Service & Store)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useAuthStore.setState({
      user: {
        id: 'user-contract-1',
        email: 'contract@example.com',
        role: 'viewer',
        tenant_id: null,
      } as any,
      status: 'AUTHENTICATED',
      token: 'initial-token',
    });
    useWorkspaceStore.setState({
      currentWorkspace: null,
      workspaces: [],
      isLoading: false,
      isResolvingWorkspace: false,
      error: null,
    });
  });

  it('unwraps backend SuccessResponse<Workspace> via wrapper.ts, stores Workspace object, and rotates JWT via switchWorkspace', async () => {
    const createdPayload = {
      id: 'ws-real-unwrap-1',
      public_id: 'ACME-9K2P4M',
      name: 'Acme Contract Lab',
      slug: 'acme-contract-lab',
      status: 'ACTIVE',
      provisioning_status: 'READY',
      updated_at: '2026-11-30T12:00:00Z',
    };

    const switchPayload = {
      access_token: 'rotated-owner-jwt',
      token_type: 'bearer',
      workspace_id: 'ws-real-unwrap-1',
      workspace_public_id: 'ACME-9K2P4M',
      workspace_name: 'Acme Contract Lab',
      workspace_slug: 'acme-contract-lab',
      role: 'OWNER',
    };

    vi.mocked(apiClient.request)
      .mockResolvedValueOnce({
        status: 201,
        data: { success: true, data: createdPayload },
      } as any)
      .mockResolvedValueOnce({
        status: 200,
        data: { success: true, data: switchPayload },
      } as any);

    const result = await useWorkspaceStore
      .getState()
      .createWorkspace('Acme Contract Lab', 'Contract test');

    expect(result.id).toBe('ws-real-unwrap-1');
    expect(useWorkspaceStore.getState().currentWorkspace?.id).toBe('ws-real-unwrap-1');
    expect(useWorkspaceStore.getState().workspaces).toHaveLength(1);
    expect(useWorkspaceStore.getState().workspaces[0].id).toBe('ws-real-unwrap-1');
    expect(useAuthStore.getState().user?.tenant_id).toBe('ws-real-unwrap-1');
    expect(useAuthStore.getState().user?.role).toBe('owner');
    expect(useAuthStore.getState().token).toBe('rotated-owner-jwt');
  });

  it('throws and sets error if switchWorkspace fails after creation', async () => {
    vi.mocked(apiClient.request)
      .mockResolvedValueOnce({
        status: 201,
        data: {
          success: true,
          data: {
            id: 'ws-real-unwrap-2',
            name: 'Switch Fail WS',
            slug: 'switch-fail-ws',
            status: 'ACTIVE',
            provisioning_status: 'READY',
            updated_at: '2026-11-30T12:00:00Z',
          },
        },
      } as any)
      .mockRejectedValueOnce(new Error('Switch endpoint failed'));

    await expect(
      useWorkspaceStore.getState().createWorkspace('Switch Fail WS')
    ).rejects.toThrow('Switch endpoint failed');

    expect(useWorkspaceStore.getState().error).toBe('Switch endpoint failed');
    expect(useWorkspaceStore.getState().isLoading).toBe(false);
    expect(useAuthStore.getState().user?.tenant_id).toBeNull();
  });
});
