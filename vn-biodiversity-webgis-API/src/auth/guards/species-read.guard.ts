import { CanActivate, ExecutionContext, ForbiddenException, Injectable, UnauthorizedException } from '@nestjs/common';
import type { Request, Response } from 'express';
import { AuthService } from '../auth.service';
import { permissionsForRoles } from '../authorization/role-permission.matrix';

export type SpeciesReadRequest = Request & { fullSpeciesView: boolean };

@Injectable()
export class SpeciesReadGuard implements CanActivate {
  constructor(private readonly auth: AuthService) {}

  async canActivate(context: ExecutionContext) {
    const http = context.switchToHttp();
    const request = http.getRequest<SpeciesReadRequest>();
    const response = http.getResponse<Response>();
    response.vary('Authorization');
    response.setHeader('Cache-Control', 'private, no-store');

    const header = request.headers.authorization;
    if (header && !header.startsWith('Bearer ')) {
      throw new UnauthorizedException('Token đăng nhập không hợp lệ.');
    }
    const user = header ? await this.auth.authenticateToken(header.slice(7)) : null;
    const permissions = user?.permissions ?? permissionsForRoles(['anonymous']);
    if (!permissions.includes('species.view.published') && !permissions.includes('species.view.full')) {
      throw new ForbiddenException('Tài khoản không có quyền xem dữ liệu loài.');
    }
    request.fullSpeciesView = !!user && !user.roles.includes('anonymous') && permissions.includes('species.view.full');
    return true;
  }
}
