import { AuthModule } from '../auth/auth.module';
import { Module } from '@nestjs/common';
import { OccurrenceController } from './occurrence.controller';
import { OccurrenceRepository } from './occurrence.repository';
import { OccurrenceService } from './occurrence.service';

@Module({
  imports: [AuthModule],
  controllers: [OccurrenceController],
  providers: [OccurrenceRepository, OccurrenceService],
})
export class OccurrenceModule {}
