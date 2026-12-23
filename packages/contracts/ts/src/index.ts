export type { components, operations, paths } from "./generated/schema";
export { OPERATIONS } from "./generated/operations";
export { TOPICS, type TopicName, type TopicPayloads } from "./generated/topics";
export {
  ApiProblemError,
  createApiClient,
  isProblem,
  newIdempotencyKey,
  unwrap,
  type ApiClient,
  type ApiClientOptions,
  type ErrorCode,
  type Problem,
  type Schemas,
} from "./client";

import type { components } from "./generated/schema";
import type { TopicName, TopicPayloads } from "./generated/topics";

/** An event envelope whose payload type follows from its topic. */
export type EventEnvelope<T extends TopicName = TopicName> = Omit<
  components["schemas"]["EventEnvelope"],
  "event_type" | "payload"
> & { event_type: T; payload: TopicPayloads[T] };
