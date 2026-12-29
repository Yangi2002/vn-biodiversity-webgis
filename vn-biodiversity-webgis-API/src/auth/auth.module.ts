import { SpeciesReadGuard } from './guards/species-read.guard';
import { MailModule } from '../mail/mail.module';
import { AccountEmailService } from './account-email.service';
import { Module } from '@nestjs/common';
import { AuthController } from './auth.controller';
import { AuthRepository } from './auth.repository';
import { AuthService } from './auth.service';
import { JwtAuthGuard } from './guards/jwt-auth.guard';
import { PermissionsGuard } from './guards/permissions.guard';
import { RolesGuard } from './guards/roles.guard';

@Module({
  imports: [MailModule],
  controllers: [AuthController],
  providers: [AuthService, AuthRepository, AccountEmailService, JwtAuthGuard, PermissionsGuard, RolesGuard, SpeciesReadGuard],
  exports: [AuthService, JwtAuthGuard, PermissionsGuard, RolesGuard, SpeciesReadGuard],
})
export class AuthModule {}
