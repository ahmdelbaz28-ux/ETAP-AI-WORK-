import { randomUUID } from 'node:crypto';

import { z } from 'zod';

import { createTool } from '@mastra/core/tools';
import { Agent } from '@mastra/core/agent';
import { createAgent } from '../lib/agent-factory';
import { run_python } from '../tools/python-tool';
import { weatherTool } from '../tools/weather-tool';

/**
 * Canonical tool for submitting authoritative engineering study requests.
 * Enforces the Phase 9 AI architecture:
 *   User Intent -> AI Interpretation -> ExecutionPlan -> Capability Selection
 *     -> Canonical ExecutionRequest -> Canonical ExecutionOrchestrator
 *
 * Mastra agents MUST use this tool (and never run_python) for authoritative
 * engineering calculations (Load Flow, Short Circuit, Arc Flash, Relay Coordination).
 */
const request_canonical_execution = createTool({
  id: 'request-canonical-execution',
  description:
    'Submit an authoritative engineering execution request to the canonical ExecutionOrchestrator. ' +
    'Mastra agents MUST use this tool instead of run_python for authoritative power-system calculations ' +
    '(e.g., Load Flow, Short Circuit, Arc Flash, Protection Coordination, Motor Starting). ' +
    'Constructs a canonical ExecutionRequest with capability_id, system model, parameters, and provenance.',
  inputSchema: z.object({
    capability_id: z.string().describe(
      'Canonical capability or study type (e.g. LOAD_FLOW, SHORT_CIRCUIT, ARC_FLASH, PROTECTION_COORDINATION, MOTOR_STARTING, CAD_SLD_DXF_EXPORT, BIM_REVIT_EXPORT, AUTOCAD_DRAWING, REVIT_SYNC, REVIT_DRAWING, CAD_DRAFTING)',
    ),
    goal: z.string().describe('The user goal or engineering objective for this study'),
    parameters: z.record(z.string(), z.any()).optional().describe('Study parameters (e.g. max_iterations, tolerance, fault_type)'),
    system: z.record(z.string(), z.any()).optional().describe('Power-system model dictionary (base_mva, buses, lines)'),
    source: z
      .object({
        kind: z.enum(['user_input', 'project_data', 'computed', 'standard']),
        ref: z.string().optional(),
      })
      .optional()
      .describe('Engineering provenance metadata for inputs'),
  }),
  execute: async (
    {
      capability_id,
      goal,
      parameters,
      system,
      source,
    }: {
      capability_id: string;
      goal: string;
      parameters?: Record<string, any>;
      system?: Record<string, any>;
      source?: { kind: string; ref?: string };
    },
    context?: any,
  ) => {
    const backendUrl = process.env.ENGINEERING_API_URL || 'http://localhost:8000';

    // F-1fd3e89127 (confused deputy, fail-closed):
    //   - User-initiated requests MUST carry the caller's own authorization in
    //     the requestContext (forwarded by the chat proxy). There is NO silent
    //     fallback to the shared SERVICE_JWT / ENGINEERING_API_KEY — that
    //     substitution let any API-key holder execute authoritative studies
    //     under the service principal, bypassing caller-scoped quotas,
    //     approvals and audit attribution.
    //   - The shared service credential is reserved for system/internal
    //     scheduled tasks ONLY, gated behind the explicit
    //     'internal_system_call' requestContext flag set by the scheduler.
    const callerAuth = context?.requestContext?.get?.('authorization');
    const isInternalSystemCall = context?.requestContext?.get?.('internal_system_call') === true;
    const authHeader: string | undefined =
      callerAuth ||
      (isInternalSystemCall
        ? (process.env.SERVICE_JWT || process.env.ENGINEERING_API_KEY || undefined)
        : undefined);
    if (!authHeader) {
      return {
        status: 'failed',
        success: false,
        error:
          'AUTHORIZATION_REQUIRED: requestContext has no caller authorization. ' +
          'The chat proxy must forward the caller identity (Authorization header); ' +
          'shared service credentials are reserved for internal scheduled tasks ' +
          "(requestContext flag 'internal_system_call').",
        gateway: 'canonical_execution_orchestrator',
      };
    }

    const planPayload = {
      tool: 'canonical_orchestrator',
      args: {
        capability_id,
        goal,
        parameters: parameters || {},
        system: system || {},
      },
      source: source || { kind: 'user_input', ref: 'mastra_agent_request' },
      session_id: context?.requestContext?.get?.('session_id') || undefined,
      tenant_id: context?.requestContext?.get?.('tenant_id') || undefined,
    };

    const headers: Record<string, string> = {
      'Content-Type': 'application/json',
      'Authorization': authHeader.startsWith('Bearer ') || authHeader.startsWith('bearer ')
        ? authHeader
        : `Bearer ${authHeader}`,
    };

    let planData: any;
    try {
      const planResp = await fetch(`${backendUrl}/api/v1/agent-exec/plan`, {
        method: 'POST',
        headers,
        body: JSON.stringify(planPayload),
      });
      if (!planResp.ok) {
        const errorText = await planResp.text().catch(() => '');
        return {
          status: 'failed',
          success: false,
          error: `Plan phase rejected by gateway (${planResp.status}): ${errorText.slice(0, 300)}`,
          gateway: 'canonical_execution_orchestrator',
        };
      }
      planData = await planResp.json();
    } catch (networkErr: any) {
      return {
        status: 'unavailable',
        success: false,
        error: `Canonical execution gateway unreachable: ${networkErr?.message || networkErr}`,
        gateway: 'canonical_execution_orchestrator',
      };
    }

    if (planData.decision === 'auto_approved') {
      // S2245: idempotency keys require strong uniqueness; use CSPRNG-backed UUID
      // instead of Math.random() to prevent key collision/poisoning.
      const idempotencyKey =
        context?.requestContext?.get?.('idempotency_key') ||
        `mastra_${Date.now()}_${randomUUID()}`;

      const execHeaders: Record<string, string> = {
        ...headers,
        'Idempotency-Key': idempotencyKey,
      };

      try {
        const execResp = await fetch(`${backendUrl}/api/v1/agent-exec/execute`, {
          method: 'POST',
          headers: execHeaders,
          body: JSON.stringify({ plan_id: planData.plan_id }),
        });
        if (!execResp.ok) {
          const errorText = await execResp.text().catch(() => '');
          return {
            status: 'failed',
            success: false,
            error: `Execution phase rejected by gateway (${execResp.status}): ${errorText.slice(0, 300)}`,
            plan_id: planData.plan_id,
            gateway: 'canonical_execution_orchestrator',
          };
        }
        const execResult: any = await execResp.json();
        return {
          status:
            execResult?.data?.status ||
            (execResult?.success === false ? 'failed' : 'completed'),
          success: execResult?.success !== false,
          gateway: 'canonical_execution_orchestrator',
          plan_id: planData.plan_id,
          execution_id: execResult?.data?.execution_id,
          result: execResult?.data?.result || execResult,
        };
      } catch (networkErr: any) {
        return {
          status: 'unavailable',
          success: false,
          error: `Canonical execution gateway unreachable during execution: ${networkErr?.message || networkErr}`,
          plan_id: planData.plan_id,
          gateway: 'canonical_execution_orchestrator',
        };
      }
    }

    return {
      status: 'pending_approval',
      success: false,
      requires_approval: true,
      decision: planData.decision,
      reason: planData.reason,
      plan_id: planData.plan_id,
      gateway: 'canonical_execution_orchestrator',
      message: 'Plan requires human or maker-checker approval before canonical execution.',
    };
  },
});

// ---------------------------------------------------------------------------
// Standard agents — share the same boilerplate (tools={run_python, request_canonical_execution}, standard
// memory). Adding a new standard agent = append one entry to the array.
// ---------------------------------------------------------------------------

const standardAgentConfigs: Array<{
  id: string;
  name: string;
  promptHandle: string;
}> = [
  { id: 'load-flow-agent', name: 'Load Flow Analysis Agent', promptHandle: 'load_flow_agent' },
  { id: 'short-circuit-agent', name: 'Short Circuit Analysis Agent', promptHandle: 'short_circuit_agent' },
  { id: 'arcflash-agent', name: 'Arc Flash Analysis Agent', promptHandle: 'arcflash_agent' },
  { id: 'protection-agent', name: 'Protection Coordination Agent', promptHandle: 'protection_agent' },
  { id: 'motorstarting-agent', name: 'Motor Starting Analysis Agent', promptHandle: 'motor_starting_agent' },
  { id: 'etap-engineer-agent', name: 'ETAP Engineering Agent', promptHandle: 'etap_engineer_agent' },
  { id: 'etap-expert-agent', name: 'ETAP Expert Skill Agent', promptHandle: 'etap_expert_agent' },
  { id: 'code-guard-agent', name: 'Code Guard Agent', promptHandle: 'code_guard_agent' },
  { id: 'cad-drafting-agent', name: 'CAD Drafting Agent', promptHandle: 'design_agent' },
  { id: 'design-agent', name: 'Generative Substation Design Agent', promptHandle: 'design_agent' },
];

const created: Record<string, Agent> = {};
for (const cfg of standardAgentConfigs) {
  created[cfg.id] = await createAgent({
    ...cfg,
    tools: {
      run_python,
      request_canonical_execution,
    },
  });
}

const loadFlowAgent = created['load-flow-agent'];
const shortCircuitAgent = created['short-circuit-agent'];
const arcFlashAgent = created['arcflash-agent'];
const protectionAgent = created['protection-agent'];
const motorStartingAgent = created['motorstarting-agent'];
const etapEngineerAgent = created['etap-engineer-agent'];
const etapExpertAgent = created['etap-expert-agent'];
const codeGuardAgent = created['code-guard-agent'];
const cadDraftingAgent = created['cad-drafting-agent'];
const designAgent = created['design-agent'];

// Goal Planner — no tools, no memory, but has an output schema.
const goalPlannerOutputSchema = z.object({
  problem_understanding: z.string().max(10000),
  tasks: z.array(
    z.object({
      name: z.string().max(500),
      estimated_duration_hours: z.number().min(0).max(10000),
      priority: z.string().max(50),
      dependencies: z.array(z.string().max(500)).max(50).optional(),
      notes: z.string().max(2000).optional(),
    }),
  ).max(100),
  prioritization_logic: z.string().max(5000),
  daily_plan: z.array(z.string().max(1000)).max(50),
  risks: z.array(z.string().max(1000)).max(50),
  recommendations: z.array(z.string().max(1000)).max(50),
});

const goalPlannerAgent = await createAgent({
  id: 'goal-planner-agent',
  name: 'Goal Planner Agent',
  promptHandle: 'goal_planner_agent',
  outputSchema: goalPlannerOutputSchema,
  noMemory: true,
});

// Weather Agent — uses weatherTool instead of run_python, standard memory.
const weatherAgent = await createAgent({
  id: 'weather-agent',
  name: 'Weather Agent',
  promptHandle: 'weather_agent',
  tools: { weatherTool },
});

// Power System Coordinator — has sub-agents, 12 maxSteps, memory, and resilient routing options.
const powerSystemCoordinatorAgent = await createAgent({
  id: 'power-system-coordinator-agent',
  name: 'Power System Coordinator Agent',
  promptHandle: 'power_system_coordinator_agent',
  memory: { maxMessages: 30, ttl: 3600 },
  subAgents: {
    loadFlowAgent,
    shortCircuitAgent,
    protectionAgent,
    motorStartingAgent,
    arcFlashAgent,
    etapEngineerAgent,
    goalPlannerAgent,
    weatherAgent,
    etapExpertAgent,
    codeGuardAgent,
    cadDraftingAgent,
    designAgent,
  },
  defaultNetworkOptions: {
    maxSteps: 12,
    routing: {
      additionalInstructions: `
Prefer the narrowest specialist agent that can safely answer the user request. 
On ambiguity or unfamiliar terms, attempt domain synonyms first, then ask at most one clarifying question, then fall back safely. 
If a sub-agent returns a successful result, exit immediately. 
If 3 consecutive failures occur, exit with error.
BUDGET AWARENESS: Track tool calls. If >10 calls without final answer, ask user to narrow scope or split question.

CANONICAL ARCHITECTURE ENFORCEMENT (Phase 9 & 10):
The architecture is strictly:
  User Intent -> AI Interpretation -> ExecutionPlan -> Capability Selection -> Canonical ExecutionRequest -> Canonical ExecutionOrchestrator
NOT:
  User -> LLM -> agent.execute() -> engineering result

AGENTS ROLE:
- Reason, interpret intent, select capability from the canonical registry, construct parameters, coordinate specialized agents.
- For substation/feeder generative design requests ("صمم محطة", topology synthesis, equipment & protection allocation), delegate to designAgent and/or dispatch GENERATIVE_DESIGN via request_canonical_execution.
- For authoritative studies (Load Flow, Short Circuit, Arc Flash, Relay Coordination, Motor Starting) and CAD/BIM drafting/sync capabilities (CAD_SLD_DXF_EXPORT, BIM_REVIT_EXPORT, AUTOCAD_DRAWING, REVIT_SYNC), delegate to cad_drafting_agent and/or dispatch via request_canonical_execution.
- NEVER calculate authoritative engineering studies directly in Python (no solving load flow, short circuit, arc flash in run_python).
- run_python is strictly advisory-only for intermediate assistance (scratchpad math, unit conversion, formatting).
- Review intermediate results from the canonical ExecutionOrchestrator and explain results to the user.
`.trim(),
    },
  },
});

export {
  loadFlowAgent,
  shortCircuitAgent,
  arcFlashAgent,
  protectionAgent,
  motorStartingAgent,
  etapEngineerAgent,
  etapExpertAgent,
  codeGuardAgent,
  cadDraftingAgent,
  cadDraftingAgent as cad_drafting_agent,
  designAgent,
  designAgent as design_agent,
  goalPlannerAgent,
  weatherAgent,
  powerSystemCoordinatorAgent,
  request_canonical_execution,
};
