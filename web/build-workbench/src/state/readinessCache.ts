import type { ProductType, Readiness } from "../types.ts";

export interface ReadinessReadOptions {
  fresh?: boolean;
}

type ReadinessLoader = (productType: ProductType) => Promise<Readiness>;

interface CachedReadiness {
  generation: number;
  readiness: Readiness;
}

export class ReadinessCache {
  private generation = 0;
  private readonly values = new Map<ProductType, CachedReadiness>();
  private readonly requestVersions = new Map<ProductType, number>();
  private readonly load: ReadinessLoader;

  constructor(load: ReadinessLoader) {
    this.load = load;
  }

  replacePreview(readiness: Readiness): void {
    this.generation += 1;
    this.values.clear();
    this.requestVersions.clear();
    this.values.set(readiness.productType, {
      generation: this.generation,
      readiness,
    });
  }

  async read(
    productType: ProductType,
    options: ReadinessReadOptions = {},
  ): Promise<Readiness> {
    const cached = this.values.get(productType);
    if (!options.fresh && cached?.generation === this.generation) {
      return cached.readiness;
    }

    const generation = this.generation;
    const requestVersion = (this.requestVersions.get(productType) ?? 0) + 1;
    this.requestVersions.set(productType, requestVersion);
    const readiness = await this.load(productType);
    if (
      this.generation === generation
      && this.requestVersions.get(productType) === requestVersion
    ) {
      this.values.set(productType, { generation, readiness });
    }
    return readiness;
  }
}
