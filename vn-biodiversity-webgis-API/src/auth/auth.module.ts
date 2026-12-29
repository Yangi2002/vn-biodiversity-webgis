import { SpeciesReadGuard } from './guards/species-read.guard';
import { Module } from '@nestjs/common';
import { AuthController } from './auth.controller';
import { AuthRepository } from './auth.repository';
import { AuthService } from './auth.service';
import { JwtAuthGuard } from './guards/jwt-auth.guard';
import { PermissionsGuard } from './guards/permissions.guard';
import { RolesGuard } from './guards/roles.guard';

@Module({
  controllers: [AuthController],
  providers: [AuthService, AuthRepository, JwtAuthGuard, PermissionsGuard, RolesGuard, SpeciesReadGuard],
  exports: [AuthService, JwtAuthGuard, PermissionsGuard, RolesGuard, SpeciesReadGuard],
})
export class AuthModule {}
