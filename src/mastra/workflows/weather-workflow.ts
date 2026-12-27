import { createStep, createWorkflow } from '@mastra/core/workflows';
import { z } from 'zod';
import { getSystemPrompt } from '../prompts';

const forecastSchema = z.object({
  date: z.string(),
  maxTemp: z.number(),
  minTemp: z.number(),
  precipitationChance: z.number(),
  condition: z.string(),
  location: z.string(),
});

const fetchWeather = createStep({
  id: 'fetch-weather',
  description: 'Fetches weather forecast for a given city',
  inputSchema: z.object({
    city: z.string().describe('The city to get the weather for'),
  }),
  outputSchema: forecastSchema,
  execute: async ({ inputData }) => {
    if (!inputData) {
      throw new Error('Input data not found');
    }

    // X-4763ca739a: weather is a PILOT capability that is NOT authorized for
    // live execution. Deterministic fail-closed gate — identical to the one in
    // ../tools/weather-tool.ts — thrown BEFORE any geocoding or external
    // weather network call so the registered workflow cannot bypass the pilot
    // authorization control. The previous live open-meteo fetches
    // (geocoding-api.open-meteo.com + api.open-meteo.com) are removed from
    // the active path and must only be restored together with a pilot
    // authorization gate.
    throw new Error(
      "PILOT_NOT_AUTHORIZED: Capability 'weather' is a PILOT capability and is not authorized for live execution."
    );
  },
});

const planActivities = createStep({
  id: 'plan-activities',
  description: 'Suggests activities based on weather conditions',
  inputSchema: forecastSchema,
  outputSchema: z.object({
    activities: z.string(),
  }),
  execute: async ({ inputData, mastra }) => {
    const forecast = inputData;

    if (!forecast) {
      throw new Error('Forecast data not found');
    }

    const agent = mastra?.getAgent('weatherAgent');
    if (!agent) {
      throw new Error('Weather agent not found');
    }

    const activityPromptTemplate = await getSystemPrompt('weather_activity_planner');
    const prompt = `${activityPromptTemplate}\n\nBased on the following weather forecast for ${forecast.location}, suggest appropriate activities:
      ${JSON.stringify(forecast, null, 2)}`;

    const response = await agent.stream([
      {
        role: 'user',
        content: prompt,
      },
    ]);

    let activitiesText = '';

    for await (const chunk of response.textStream) {
      process.stdout.write(chunk);
      activitiesText += chunk;
    }

    return {
      activities: activitiesText,
    };
  },
});

const weatherWorkflow = createWorkflow({
  id: 'weather-workflow',
  inputSchema: z.object({
    city: z.string().describe('The city to get the weather for'),
  }),
  outputSchema: z.object({
    activities: z.string(),
  }),
})
  .then(fetchWeather)
  .then(planActivities);

weatherWorkflow.commit();

export { weatherWorkflow };
