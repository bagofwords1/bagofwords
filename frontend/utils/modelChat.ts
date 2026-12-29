/** A new chat that runs on this trained model, with the agents and harness it was trained for. */
export function modelChatLink(run: any) {
  if (run?.status !== 'ready' || !run.output_model_id || run.recipe?.model_type === 'decision' || run.metrics?.health === 'unavailable') return null
  return {
    path: '/sessions/new',
    query: { agents: run.agent_ids.join(','), model: run.output_model_id, harness: run.recipe.harness_id || undefined },
  }
}
