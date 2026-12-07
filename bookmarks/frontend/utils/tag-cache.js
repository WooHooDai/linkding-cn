import { api } from "../api.js";
import { sortTagsForAutocomplete } from "./tag-kernel.mjs";

// 排序规则在 tag-kernel.mjs，这里保留原有 import 路径。
// 必须 import 出一个本地绑定再 re-export：`export {x} from` 不产生本地名字，
// getTags 里引用 x 会变成 ReferenceError，整个候选加载就中断了
export { sortTagsForAutocomplete };

class Cache {
  constructor(api) {
    this.api = api;

    // Reset cached tags after a form submission
    document.addEventListener("turbo:submit-end", () => {
      this.tagsPromise = null;
    });
  }

  getTags() {
    if (!this.tagsPromise) {
      this.tagsPromise = this.api
        .getTags({
          limit: 5000,
          offset: 0,
        })
        .then(sortTagsForAutocomplete)
        .catch((e) => {
          console.warn("Cache: Error loading tags", e);
          return [];
        });
    }

    return this.tagsPromise;
  }
}

export const cache = new Cache(api);
