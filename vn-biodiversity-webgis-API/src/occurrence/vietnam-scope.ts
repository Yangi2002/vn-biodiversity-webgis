// Shared SQL fragments for GBIF queries using the occurrence alias "o".
// The bounding box covers neighboring countries. Reject conflicting GADM codes
// even when the original GBIF record reports countryCode = VN.
export const VIETNAM_OCCURRENCE = `
  upper(trim(o.source_payload ->> 'countryCode')) = 'VN'
  AND coalesce(nullif(upper(trim(o.source_payload #>> '{gadm,level0,gid}')), ''), 'VNM') = 'VNM'
  AND coalesce(nullif(upper(trim(o.source_payload #>> '{gadm,level1,gid}')), ''), 'VNM.') LIKE 'VNM.%'
`;

// A continent or a free-text locality cannot serve as a province.
export const VIETNAM_REGION = `nullif(trim(o.source_payload #>> '{gadm,level1,name}'), '')`;
