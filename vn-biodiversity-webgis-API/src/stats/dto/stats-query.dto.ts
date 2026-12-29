export interface StatsDashboardQueryDto {
  section?: 'composition' | 'temporal' | 'taxonomy' | 'reserves' | 'iucn' | 'comparison';
  sourceGroup?: 'all' | 'animal' | 'plant' | 'insect' | 'fungi' | 'protista';
  yearFrom?: string;
  yearTo?: string;
  basisOfRecord?: string;
  hasImage?: 'all' | 'true' | 'false';
  search?: string;
  reserveId?: string;
  className?: string;
  order?: string;
  family?: string;
  genus?: string;
  qualityGrade?: string;
  regions?: string[];
  speciesKeys?: string[];
  rank?: 'class' | 'order' | 'family' | 'genus';
  page?: string;
}
