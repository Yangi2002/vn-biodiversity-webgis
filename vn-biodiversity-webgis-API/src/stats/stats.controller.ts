import { UseGuards } from '@nestjs/common';
import { SpeciesReadGuard } from '../auth/guards/species-read.guard';
import { Controller, Get, Query } from '@nestjs/common';
import type { StatsDashboardQueryDto } from './dto/stats-query.dto';
import { StatsService } from './stats.service';

@UseGuards(SpeciesReadGuard)
@Controller('stats')
export class StatsController {
  constructor(private readonly statsService: StatsService) {}

  @Get('region-options')
  getRegionOptions() {
    return this.statsService.getRegionOptions();
  }

  @Get('reserve-options')
  getReserveOptions() {
    return this.statsService.getReserveOptions();
  }

  @Get('summary')
  getSummary(@Query() query: StatsDashboardQueryDto) {
    return this.statsService.getSummary(query);
  }

  @Get('dashboard')
  getDashboard(@Query() query: StatsDashboardQueryDto) {
    return this.statsService.getDashboard(query);
  }

}
