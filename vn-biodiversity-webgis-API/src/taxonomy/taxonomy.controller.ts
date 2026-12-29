import { UseGuards } from '@nestjs/common';
import { SpeciesReadGuard } from '../auth/guards/species-read.guard';
import { Controller, Get, Param, Query } from '@nestjs/common';
import type { TaxonomySearchQueryDto } from './dto/taxonomy-search-query.dto';
import { TaxonomyService } from './taxonomy.service';

@UseGuards(SpeciesReadGuard)
@Controller('taxonomy')
export class TaxonomyController {
  constructor(private readonly taxonomyService: TaxonomyService) {}

  @Get('search')
  search(@Query() query: TaxonomySearchQueryDto) {
    return this.taxonomyService.search(query);
  }

  @Get('tree')
  treeRoots() {
    return this.taxonomyService.treeRoots();
  }

  @Get('tree/:taxonId/path')
  treePath(@Param('taxonId') taxonId: string) {
    return this.taxonomyService.treePath(taxonId);
  }

  @Get('tree/:taxonId/children')
  treeChildren(@Param('taxonId') taxonId: string) {
    return this.taxonomyService.treeChildren(taxonId);
  }
}
