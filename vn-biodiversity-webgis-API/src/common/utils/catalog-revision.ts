// Version cache keys so in-flight reads cannot repopulate a newly published catalog.
export let catalogRevision = 0;

export function catalogPublished() {
  catalogRevision++;
}
