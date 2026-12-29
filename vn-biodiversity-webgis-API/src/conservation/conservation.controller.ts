import { UseGuards, Req } from '@nestjs/common';
import { SpeciesReadGuard, type SpeciesReadRequest } from '../auth/guards/species-read.guard';
import { Controller, Get, Query } from '@nestjs/common';
import { ConservationService } from './conservation.service';
import type { ConservationQueryDto } from './dto/conservation-query.dto';

@UseGuards(SpeciesReadGuard)
@Controller('conservation')
export class ConservationController {
  constructor(private readonly conservationService: ConservationService) {}

  @Get('endangered-species')
  async endangeredSpecies(@Req() request: SpeciesReadRequest, @Query() query: ConservationQueryDto) {
    const response = await this.conservationService.findEndangeredSpecies(query);
    if (request.fullSpeciesView) return response;
    return {
      ...response,
      items: response.items.map(item => ({
        ...item, assessor: null, contributors: null, distributionVietnam: null, habitat: null,
      })),
    };
  }
}
