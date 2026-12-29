import { Body, Controller, Get, Post, Query, Req, UseGuards } from '@nestjs/common';
import { Permissions } from '../auth/decorators/permissions.decorator';
import { PermissionsGuard } from '../auth/guards/permissions.guard';
import type { AuthTokenPayload } from '../auth/types/auth-user.type';
import { DataGovernanceService } from './data-governance.service';
import { Roles } from '../auth/decorators/roles.decorator';
import { JwtAuthGuard } from '../auth/guards/jwt-auth.guard';
import { RolesGuard } from '../auth/guards/roles.guard';

@UseGuards(JwtAuthGuard, RolesGuard, PermissionsGuard)
@Roles('administrator')
@Controller('data-governance')
export class DataGovernanceController {
  constructor(private readonly service: DataGovernanceService) {}

  @Get('requests')
  @Permissions('species.review')
  list(@Query('status') status?: string, @Query('sourceTable') sourceTable?: string, @Query('page') page?: string) {
    return this.service.list(status, sourceTable, page);
  }

  @Post('requests/review')
  @Permissions('species.review', 'species.publish')
  review(@Req() request: { user: AuthTokenPayload }, @Body() body: unknown) {
    return this.service.review(request.user.sub, body);
  }
}
