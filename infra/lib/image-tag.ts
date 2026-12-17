import { Construct } from 'constructs';

/**
 * The image tag that a deploy gives in context, or latest without one. CI tags each image with the full ID of the
 * commit that merged it into main, so anything else stops the deploy before it reaches AWS. An empty tag, from a
 * lookup that found nothing, would otherwise fail halfway through the update.
 */
export function imageTagFromContext(scope: Construct, contextKey: string): string {
  const tag: unknown = scope.node.tryGetContext(contextKey) ?? 'latest';
  if (typeof tag === 'string' && /^([0-9a-f]{40}|latest)$/.test(tag)) {
    return tag;
  }
  throw new Error(
    `${contextKey} is ${JSON.stringify(tag)}, but it must be the full ID of a commit on main, or latest. ` +
      'Did the image lookup fail?'
  );
}
