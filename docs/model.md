# Learning and evaluating transferable security fixes

## Learning task

Given a reviewed upgrade in repository A and a snapshot of repository B, predict which typed usage sites in B need an equivalent change. For each candidate site, rank a small catalog of legal edit operations and bind their arguments to symbols that exist in B. The output is an edit plan with evidence or an explicit abstention. An isolated Java worker constructs and verifies the patch.

The deterministic pilot uses the typed-rule baseline. Graft trains and serves the learned ranker and promotes each supported operation when its independent evaluation gate passes. A newly approved seed is an input example at prediction time. Updating production weights is a separate, versioned training and evaluation process. This lets a customer benefit immediately from a new seed while retaining the ability to reproduce an earlier proposal.

## Training examples and labels

| Source | How it contributes | Limitation |
| --- | --- | --- |
| Licensed public Java/Maven histories | Find upgrades of the same library and old/new API across independent repositories. Link before/after trees, dependency coordinates, typed caller changes, and passing builds. | Check licensing and provenance. Maintainers may bundle unrelated cleanup into the upgrade. |
| Reproducible dependency-update failures | Evaluate environment reconstruction, failure recognition and repair attempts. BUMP contains 571 reproducible breaking updates from 153 Java projects. | This measures general upgrade failures. Security-specific labels and verified paired adaptations must be curated separately. [BUMP benchmark](https://arxiv.org/abs/2401.09906) |
| Customer-reviewed pilot history | Capture correct matches, wrong bindings, necessary human edits, and unsupported cases. Obtain explicit consent for the approved data use and retention boundary. | An ignored PR has an unknown outcome. Treating silence as a negative label would bias the model. |
| Expert-labeled security cases | Review examples where tenant context, identity, permissions, or defaults must survive the upgrade. Include deceptively similar call sites requiring different changes. | These labels are expensive. Reserve independent cases for evaluation and review disagreements. |

Each example records a provenance identifier, license or consent, project family, library family, from/to versions, seed before/after SHAs, target before/after SHAs, module/build profile, changed symbols, canonical operation, label source, and the evidence behind the label. Strip credentials and irrelevant surrounding code. Store a manifest of dataset and parser versions alongside each experiment.

**Constructing training pairs.** Start with a verified upgrade, isolate the minimal relevant edit, and locate an independently reviewed adaptation of the same change. Use the first as the seed and the second as the target. If a family has only one reliable example, it can support edit extraction or baseline testing but cannot establish cross-repository transfer. Sample hard negatives from the same package, API overload or wrapper where the correct response is a different edit or abstention. Preserve the pre-upgrade target as the model input.

## Inference pipeline

1. **Resolve the build.** Freeze the repository SHA, toolchain, effective Maven profile, module graph, and resolved library coordinates. Account for inherited versions, imported BOMs and transitive dependencies. Treat unresolved symbols as missing evidence. [Maven dependency mechanism](https://maven.apache.org/guides/introduction/introduction-to-dependency-mechanism.html)
2. **Extract the seed.** Use typed syntax trees to align the reviewed before/after code. Capture the receiver type, method signature, argument roles, surrounding control flow, and dependency version change. OpenRewrite's lossless semantic trees retain syntax and type information needed to apply small reviewable edits. [OpenRewrite semantic trees](https://docs.openrewrite.org/concepts-and-explanations/lossless-semantic-trees)
3. **Generate candidates.** Enumerate candidates by dependency coordinates, resolved typed references, and the module graph. Distinguish reactor-wide POM edits from module-local caller edits. Emit `unresolved_type_attribution` and `needs_review` when lexical or package references match but relevant AST receiver types remain unresolved, including when generated types are missing. Persist unresolved paths and preserve the inventory even when the ranker abstains. [OpenRewrite type attribution](https://docs.openrewrite.org/reference/type-attribution)
4. **Rank bindings and predict when to abstain.** Start with same-type symbol ranking using identifier, role and scope features. Compare that baseline with a trained, self-hosted ranker on decoy variables, wrappers and missing context. Consume the [bounded typed index](contracts/manifests/index-manifest.schema.json), which carries argument shape, in-scope candidate types and roles, guard evidence and provenance digests. Incomplete context routes to review. A learned score can prioritize a site or binding, and the Java worker independently verifies the proposed binding.
5. **Constrain edits.** Initially support changing a Maven version/property, replacing an imported type, changing a method name with a known typed receiver, and mapping an existing argument to a reviewed replacement signature. Bind arguments from target code using type, scope and semantic role. A security context can be mapped only when the reviewed role and local data flow agree. Ambiguous identities, new authorization logic, or missing context produce abstention. Catalog rules enforce allowed files, maximum change size and preservation of required checks.
6. **Verify the assembled patch.** Combine module-level and call-site edits into one plan. Reparse, resolve types, compile, and run the approved build and behavior tests. Detect edits to excluded files and reject unsupported operations. Preserve each result against the exact input SHAs, bundle, profile and toolchain. A green test run is one evidence item. A maintainer reviews whether the behavior is appropriate.

Keep candidate vectors in immutable tenant-scoped snapshots. Record which enumerated sites were evaluated and which still need review. Use synthetic AST counterfactuals for hard negatives and training experiments. Measure promotion on independent reviewed examples with known provenance.

## Example model contract

The example conforms to the [edit-plan schema](contracts/manifests/edit-plan.schema.json). The identifiers are fictional.

```json
{
  "version": 1,
  "seed_index": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "target_index": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "base_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "engine_kind": "ranker",
  "engine_bundle": "sha256:cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc",
  "policy_digest": "sha256:dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd",
  "tool_digest": "sha256:eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
  "operations": [
    {
      "kind": "update_maven_property",
      "path": "pom.xml",
      "property": "client.version",
      "old_version": "4.2.0",
      "new_version": "4.2.1"
    },
    {
      "kind": "replace_method",
      "site": {
        "path": "src/main/java/example/orders/ClientFactory.java",
        "symbol": "example.orders.ClientFactory#create",
        "receiver_type": "example.auth.Client",
        "signature": "forTenant(java.lang.String)"
      },
      "replacement": "scopedTo(java.lang.String)"
    }
  ],
  "abstentions": [],
  "validation": [
    "compile",
    "unit",
    "behavior"
  ]
}
```

The Java worker resolves the site again and checks argument data flow. An abstention reports a versioned reason such as `unresolved_type_attribution`, `unresolved_dependency`, `ambiguous_binding`, `unsupported_operation`, or `low_confidence` through the [worker contract](contracts/work-message.schema.json).

An edit plan carries per-site abstentions alongside safe operations. Verification records `scope_complete` and proves the edit set against the effective dependencies and approved tests. A partial plan with verified edits can enter review only under the partial-publication policy, with all unresolved sites shown in the draft. An abstention-only plan goes to review without generating a patch. Deployment coverage still requires proof for the entire workload.

## Evaluation and promotion

Split by repository family and time before building training pairs. Keep forks, duplicates, backports, and copies of one adaptation together. A test scenario provides its reviewed seed, simulating what the customer has at prediction time. Hide the target's future fix, test outcome, PR comments, and downstream deployments from the model. Report results separately on held-out repositories using familiar upgrade families and on entirely unseen upgrade families.

| Question | Measure |
| --- | --- |
| Did we find the affected services? | Repository recall on a maintainer-labeled inventory, including eligible services the indexer missed |
| Can a reviewer find the right caller quickly? | Recall at a fixed candidate budget per repository, broken down by API family and build profile |
| Does the learned model earn its cost? | Compare with a version-bump-only baseline and a typed-rule baseline at equal review budgets. Measure accepted repairs, reviewer minutes, and abstentions. |
| Are suggested edits correct? | Independent maintainer judgments, build/test pass rate, and rework per accepted PR. Report critical semantic mistakes separately. |
| Does the model abstain appropriately? | Precision versus proposal coverage, confidence calibration, missing-data cases, and differences across customer and library families |
| Does the product help a customer ship? | Median review minutes per eligible target, time to verified deployment, false claims of fixed status, and sandbox cost per merged change |

Use a validation set to calibrate scores and select thresholds per operation family. Collect shadow results before enabling model-assisted publication. The deterministic pilot follows its own gate. Agree on the review workload with the pilot team. A critical semantic violation blocks promotion of that operation until corrected and reevaluated. Require enough independent examples to report uncertainty alongside precision. Sparse operation families stay in shadow mode.

Publish the [bundle manifest](contracts/manifests/model-bundle.schema.json) with a detached signature. A tenant-scoped release operator verifies the signed manifest and scorecard, then approves or withdraws it through the engine-bundle API. The signed manifest names the approved operation families. Each named family needs its own passing scorecard. Rotate the default baseline through the approval catalog without rewriting tenant policy or open drafts. Pin the approved rule or ranker and any shadow ranker in campaign scope. Serving always rechecks withdrawal for new work. Record the bundle on every attempt. Compare the candidate to the current bundle on the same frozen benchmark. Roll back new generation by selecting the previous approved bundle in a successor campaign. Abstain on families outside the pinned publication bundle and keep their sites visible. A family withdrawal freezes its bundle for publication. Review outstanding drafts and release a new bundle for the still-qualified families.

## Model implementation and operations

| Stage | Design choice | Persisted artifact |
| --- | --- | --- |
| Canonicalize | Encode changed typed symbols, receiver, method and arity, argument roles, dependency coordinates and normalized tree edits. Preserve control-flow guards. Tokenize local identifier text separately. Set an input budget and abstain if its truncation removes the binding context. | Versioned feature schema, tokenizer digest and before/after tree hashes |
| Learn the first ranker | Use a calibrated structural model over typed role, scope, provenance and guard features. Compare with deterministic and same-type identifier baselines. Treat code encoders as a follow-up experiment when independent family data supports it. | Model artifact, experiment configuration, negatives manifest and ranking results |
| Calibrate decisions | Score supported operations and candidate bindings with the structural model. Calibrate abstention by operation family using held-out projects. | Calibration data, thresholds by operation and an abstention policy |
| Evaluate | Verify operations in the pinned toolchain, compare with typed-rule and version-only baselines, and sample blinded human review. Keep unseen libraries, forks and repeated migration templates in separate test strata. | Signed scorecard with denominators, confidence intervals, reviewer agreement and critical behavior failures |
| Release | Register bundle in shadow mode, compare its decisions against the current model on identical inputs, canary selected tenants, then promote per operation family. An independent reviewer signs the approval. | Bundle digest, permitted cohorts, training rights manifest and rollback pointer |
| Observe | Track feature-resolution rate, retrieval misses, proposal acceptance, abstentions, changed bindings, verifier failures and reviewer minutes. Group by ecosystem and operation. Suppress tiny customer cohorts from shared reporting. | Drift windows and incidents with links to the responsible version |

**Serving budget.** As an initial engineering target, return ranking for one indexed module within 2 seconds at p95 for up to 100 retrieved sites after deterministic filtering. Limit per-request tokens, number of candidate bindings and total compute time. Benchmark CPU batch sizes and shard sizes in the target cell. On timeout or missing bundle, keep the target unresolved, record the failure and retry on an allowed bundle. Model latency is measured separately from cold parsing and builds.

**Release statistics.** Choose a review budget and minimum useful improvement before running the experiment. Report fixes accepted per 100 proposals together with eligibility, abstention rate, missed targets and a binomial interval. Compare review time on paired tasks across projects with a project-clustered interval. Publish per-family results; a large easy family cannot qualify an untested high-impact operation. A reviewer can require extra typed constraints, retraining, or continued shadow operation.

**Feedback and privacy.** Store feedback under the tenant's original processing purpose. A separate data steward verifies license or consent, redacts the minimal relevant context and records example IDs before moving approved examples into training. Pin each training snapshot; group families before splits and prevent earlier test cases from becoming training examples in the same benchmark lineage. On withdrawal, locate contributing snapshots and bundles through that manifest, exclude future use and follow the tenant's retirement or retraining agreement. A tenant can use the global signed model with zero contribution of private examples.

**Reproducibility.** Preserve seeds, dependency locks, container digests, hardware profile, library versions and checkpoint checksums. Record tolerated numerical variation for hardware changes. Replaying a published patch uses its recorded typed edit plan and deterministic transformer. Re-evaluating today's model on the same source is a separate experiment.
