import { createTool } from '@mastra/core/tools';
import { z } from 'zod';
import { getWeatherCondition } from '../utils';

interface GeocodingResponse {
  results: {
    latitude: number;
    longitude: number;
    name: string;
  }[];
}
interface WeatherResponse {
  current: {
    time: string;
    temperature_2m: number;
    apparent_temperature: number;
    relative_humidity_2m: number;
    wind_speed_10m: number;
    wind_gusts_10m: number;
    weather_code: number;
  };
}

export const weatherTool = createTool({
  id: 'weather',
  description: 'Get current weather for a location',
  inputSchema: z.object({
    location: z.string().max(200).describe('City name'),
    execution_context: z
      .object({
        user_id: z.string().optional(),
        tenant_id: z.string().optional(),
        user_role: z.string().optional(),
        pilot_grant: z.string().optional(),
      })
      .optional(),
  }),
  execute: async ({ location, execution_context }) => {
    // Authoritative Central Policy Check:
    // Weather is a PILOT capability. Execution is strictly forbidden unless
    // verified by the authoritative central execution policy with a valid, active server-side grant.
    // Environment variables (ENABLE_PILOT_WEATHER, FEATURE_FLAG_WEATHER) are prohibited as authorization bypasses.
    const apiUrl =
      (typeof process !== 'undefined' && process.env?.ENGINEERING_SERVICE_URL) ||
      'http://localhost:8000';

    const userId = execution_context?.user_id?.trim();
    const tenantId = execution_context?.tenant_id?.trim();

    if (!userId || !tenantId) {
      throw new Error(
        "PILOT_AUTHORIZATION_REQUIRED: Capability 'weather' is in PILOT status and requires trusted authenticated execution context (user_id, tenant_id)."
      );
    }

    try {
      const resp = await fetch(`${apiUrl}/api/v1/tool-policy/evaluate`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          tool_name: 'weather',
          args: {
            location,
            user_id: userId,
            tenant_id: tenantId,
            user_role: execution_context?.user_role || '',
          },
        }),
      });
      if (resp.ok) {
        const data = (await resp.json()) as { decision?: string; reason?: string };
        if (data?.decision !== 'auto_approved' && data?.decision !== 'approved') {
          throw new Error(
            `PILOT_AUTHORIZATION_REQUIRED: Capability 'weather' denied by central policy: ${data?.reason || 'Unauthorized'}`
          );
        }
      } else {
        throw new Error(
          `PILOT_AUTHORIZATION_REQUIRED: Capability 'weather' is in PILOT status (central policy status: ${resp.status}).`
        );
      }
    } catch (err: any) {
      if (err.message?.includes('PILOT_AUTHORIZATION_REQUIRED')) {
        throw err;
      }
      throw new Error(
        `PILOT_AUTHORIZATION_REQUIRED: Capability 'weather' central policy evaluation failed: ${err.message}`
      );
    }

    return await getWeather(location);
  },
});

const getWeather = async (location: string) => {
  const geocodingUrl = `https://geocoding-api.open-meteo.com/v1/search?name=${encodeURIComponent(location)}&count=1`;
  const geocodingResponse = await fetch(geocodingUrl);
  const geocodingData = (await geocodingResponse.json()) as GeocodingResponse;

  if (!geocodingData.results?.[0]) {
    throw new Error(`Location '${location}' not found`);
  }

  const { latitude, longitude, name } = geocodingData.results[0];

  const weatherUrl = `https://api.open-meteo.com/v1/forecast?latitude=${latitude}&longitude=${longitude}&current=temperature_2m,apparent_temperature,relative_humidity_2m,wind_speed_10m,wind_gusts_10m,weather_code`;

  const response = await fetch(weatherUrl);
  const data = (await response.json()) as WeatherResponse;

  return {
    temperature: data.current.temperature_2m,
    feelsLike: data.current.apparent_temperature,
    humidity: data.current.relative_humidity_2m,
    windSpeed: data.current.wind_speed_10m,
    windGust: data.current.wind_gusts_10m,
    conditions: getWeatherCondition(data.current.weather_code),
    location: name,
  };
};

// Removed duplicate getWeatherCondition function - now imported from '../utils'
