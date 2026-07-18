import type {
  AuthorWorks,
  EntityVersion,
  ProductType,
  VersionParameterPatch,
} from "../../api/platformAuthor.ts";

export interface ReleaseTarget {
  productType: ProductType;
  entityId: string;
  entityName: string;
  version: EntityVersion;
}

export interface ReleaseParameterInput {
  migrationNotes: string;
  minPlayers: string;
  maxPlayers: string;
  majorUpgrade: boolean;
  preservePrevious: boolean;
}

export type ReleaseParameterResult =
  | { ok: true; payload: VersionParameterPatch }
  | { ok: false; reason: "invalid_player_range" };

export function findReleaseTarget(
  works: AuthorWorks,
  productType: ProductType,
  entityId: string,
  versionId: string,
): ReleaseTarget | null {
  if (productType === "scenario") {
    const entity = works.scenarios.find((scenario) => scenario.id === entityId);
    const version = entity?.versions.find((candidate) => candidate.id === versionId);
    return entity && version
      ? { productType, entityId, entityName: entity.name, version }
      : null;
  }

  const expectedKind = productType === "rule-package" ? "rule" : "background";
  const entity = works.contentPackages.find(
    (contentPackage) => contentPackage.id === entityId && contentPackage.kind === expectedKind,
  );
  const version = entity?.versions.find((candidate) => candidate.id === versionId);
  return entity && version
    ? { productType, entityId, entityName: entity.name, version }
    : null;
}

export function buildReleaseParameters(
  productType: ProductType,
  input: ReleaseParameterInput,
): ReleaseParameterResult {
  const payload: VersionParameterPatch = {
    migrationNotes: input.migrationNotes.trim() || null,
    majorUpgrade: input.majorUpgrade,
    preservePrevious: input.preservePrevious,
  };
  if (productType !== "scenario") {
    return { ok: true, payload };
  }

  const minPlayers = optionalPositiveInteger(input.minPlayers);
  const maxPlayers = optionalPositiveInteger(input.maxPlayers);
  if (
    minPlayers === undefined
    || maxPlayers === undefined
    || (minPlayers !== null && maxPlayers !== null && minPlayers > maxPlayers)
  ) {
    return { ok: false, reason: "invalid_player_range" };
  }
  return {
    ok: true,
    payload: { ...payload, minPlayers, maxPlayers },
  };
}

export function releaseConfirmationPath(
  productType: ProductType,
  entityId: string,
  versionId: string,
): string {
  return `/platform/author/releases/${encodeURIComponent(productType)}/${encodeURIComponent(entityId)}/${encodeURIComponent(versionId)}`;
}

export function isReleaseProductType(value: string): value is ProductType {
  return value === "scenario"
    || value === "background-package"
    || value === "rule-package";
}

function optionalPositiveInteger(value: string): number | null | undefined {
  const normalized = value.trim();
  if (!normalized) {
    return null;
  }
  const parsed = Number(normalized);
  return Number.isInteger(parsed) && parsed > 0 ? parsed : undefined;
}
