import { ForbiddenException, UnauthorizedException, type ExecutionContext } from '@nestjs/common';
import { describe, expect, it, jest } from '@jest/globals';
import type { AuthService } from '../auth.service';
import { SpeciesReadGuard } from './species-read.guard';

describe('Species read access', () => {
  function setup(authorization?: string) {
    const request = { headers: { authorization }, fullSpeciesView: false };
    const response = { vary: jest.fn(), setHeader: jest.fn() };
    const context = { switchToHttp: () => ({ getRequest: () => request, getResponse: () => response }) } as unknown as ExecutionContext;
    const authenticateToken = jest.fn<AuthService['authenticateToken']>();
    const guard = new SpeciesReadGuard({ authenticateToken } as unknown as AuthService);
    return { request, response, authenticateToken, read: () => guard.canActivate(context) };
  }

  it('uses public fields for an anonymous request', async () => {
    const { request, read, response } = setup();
    expect(await read()).toBe(true);
    expect(request.fullSpeciesView).toBe(false);
    expect(response.vary).toHaveBeenCalledWith('Authorization');
  });

  it('checks the current session before granting full access', async () => {
    const { request, read, authenticateToken } = setup('Bearer token');
    authenticateToken.mockResolvedValue({
      sub: 'member', sid: 'session', email: 'test@example.org', roles: ['registered-user'],
      permissions: ['species.view.full'], exp: 100,
    });
    await read();
    expect(request.fullSpeciesView).toBe(true);
    expect(authenticateToken).toHaveBeenCalledWith('token');
  });

  it('rejects invalid tokens or missing permissions', async () => {
    await expect(setup('invalid').read()).rejects.toThrow(UnauthorizedException);
    const { read, authenticateToken } = setup('Bearer token');
    authenticateToken.mockResolvedValue({
      sub: 'member', sid: 'session', email: 'test@example.org', roles: ['registered-user'], permissions: [], exp: 100,
    });
    await expect(read()).rejects.toThrow(ForbiddenException);
  });
});
