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
  }),
  execute: async ({ location }) => {
    // Fail-closed enforcement: 'weather' is a PILOT capability and disabled by default
    const allowPilotWeather =
      typeof process !== 'undefined' &&
      (process.env?.ENABLE_PILOT_WEATHER === 'true' ||
        process.env?.FEATURE_FLAG_WEATHER === 'true');
    if (!allowPilotWeather) {
      throw new Error(
        "PILOT_AUTHORIZATION_REQUIRED: Capability 'weather' is in PILOT status and currently disabled."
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
