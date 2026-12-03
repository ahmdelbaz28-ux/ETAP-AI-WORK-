import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { API_BASE_URL } from "../lib/api-config";

// Custom error type
interface ApiError {
  status: number;
  message: string;
}

// Generic API client with error handling and retries
const apiClient = {
  get: async <T>(endpoint: string): Promise<T> => {
    const token = localStorage.getItem("authToken");
    const headers: HeadersInit = {
      "Content-Type": "application/json",
    };

    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }

    const response = await fetch(`${API_BASE_URL}${endpoint}`, {
      headers,
      signal: AbortSignal.timeout(30000),
    });

    if (!response.ok) {
      const errorText = await response.text().catch(() => "Unknown error");
      const error: ApiError = {
        status: response.status,
        message: `API ${response.status}: ${errorText}`,
      };
      throw error;
    }

    return response.json();
  },

  post: async <T, U = unknown>(endpoint: string, data?: U): Promise<T> => {
    const token = localStorage.getItem("authToken");
    const headers: HeadersInit = {
      "Content-Type": "application/json",
    };

    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }

    const response = await fetch(`${API_BASE_URL}${endpoint}`, {
      method: "POST",
      headers,
      body: data ? JSON.stringify(data) : undefined,
      signal: AbortSignal.timeout(60000), // Longer timeout for POST requests
    });

    if (!response.ok) {
      const errorText = await response.text().catch(() => "Unknown error");
      const error: ApiError = {
        status: response.status,
        message: `API ${response.status}: ${errorText}`,
      };
      throw error;
    }

    return response.json();
  },

  put: async <T, U = unknown>(endpoint: string, data?: U): Promise<T> => {
    const token = localStorage.getItem("authToken");
    const headers: HeadersInit = {
      "Content-Type": "application/json",
    };

    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }

    const response = await fetch(`${API_BASE_URL}${endpoint}`, {
      method: "PUT",
      headers,
      body: data ? JSON.stringify(data) : undefined,
      signal: AbortSignal.timeout(30000),
    });

    if (!response.ok) {
      const errorText = await response.text().catch(() => "Unknown error");
      const error: ApiError = {
        status: response.status,
        message: `API ${response.status}: ${errorText}`,
      };
      throw error;
    }

    return response.json();
  },

  delete: async <T>(endpoint: string): Promise<T> => {
    const token = localStorage.getItem("authToken");
    const headers: HeadersInit = {
      "Content-Type": "application/json",
    };

    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }

    const response = await fetch(`${API_BASE_URL}${endpoint}`, {
      method: "DELETE",
      headers,
      signal: AbortSignal.timeout(30000),
    });

    if (!response.ok) {
      const errorText = await response.text().catch(() => "Unknown error");
      const error: ApiError = {
        status: response.status,
        message: `API ${response.status}: ${errorText}`,
      };
      throw error;
    }

    return response.json();
  },
};

// Custom hook for API calls
export const useApi = () => {
  const queryClient = useQueryClient();

  // Generic GET query hook
  const useGet = <T>(
    queryKey: string[],
    endpoint: string,
    options: Record<string, unknown> = {},
  ) => {
    return useQuery<T, Error>({
      queryKey,
      queryFn: () => apiClient.get<T>(endpoint),
      retry: 2,
      staleTime: 5 * 60 * 1000, // 5 minutes
      ...options,
    });
  };

  // Generic POST mutation hook
  const usePost = <T, U = unknown>(
    mutationKey: string[],
    endpoint: string,
    options: Record<string, unknown> = {},
  ) => {
    return useMutation<T, { status: number; message: string }, U>({
      mutationKey,
      mutationFn: (data: U) => apiClient.post<T, U>(endpoint, data),
      onSuccess: () => {
        // Invalidate related queries to refresh data
        void queryClient.invalidateQueries({ queryKey: mutationKey });
      },
      ...options,
    });
  };

  // Generic PUT mutation hook
  const usePut = <T, U = unknown>(
    mutationKey: string[],
    endpoint: string,
    options: Record<string, unknown> = {},
  ) => {
    return useMutation<T, { status: number; message: string }, U>({
      mutationKey,
      mutationFn: (data: U) => apiClient.put<T, U>(endpoint, data),
      onSuccess: () => {
        void queryClient.invalidateQueries({ queryKey: mutationKey });
      },
      ...options,
    });
  };

  // Generic DELETE mutation hook
  const useDelete = <T>(
    mutationKey: string[],
    endpoint: string,
    options: Record<string, unknown> = {},
  ) => {
    return useMutation<T, { status: number; message: string }, void>({
      mutationKey,
      mutationFn: () => apiClient.delete<T>(endpoint),
      onSuccess: () => {
        void queryClient.invalidateQueries({ queryKey: mutationKey });
      },
      ...options,
    });
  };

  // Specific hooks for common API endpoints
  const useHealth = (options: Record<string, unknown> = {}) => {
    return useGet<unknown>(["health"], "/health", {
      refetchInterval: 30000, // Refetch every 30 seconds
      ...options,
    });
  };

  const useAgents = (options: Record<string, unknown> = {}) => {
    return useGet<unknown[]>(["agents"], "/api/v1/agents", {
      staleTime: 2 * 60 * 1000, // 2 minutes
      ...options,
    });
  };

  const useStudies = (options: Record<string, unknown> = {}) => {
    return useGet<unknown[]>(["studies"], "/api/v1/studies", {
      staleTime: 1 * 60 * 1000, // 1 minute
      ...options,
    });
  };

  const useRunStudy = (options: Record<string, unknown> = {}) => {
    return usePost<unknown, unknown>(["run-study"], "/api/v1/studies/run", {
      retry: 1,
      ...options,
    });
  };

  const useValidateSystem = (options: Record<string, unknown> = {}) => {
    return usePost<unknown, unknown>(["validate-system"], "/api/v1/system/validate", {
      ...options,
    });
  };

  const useChatWithAgent = (options: Record<string, unknown> = {}) => {
    return usePost<unknown, { agentId: string; message: string }>(["chat"], "/api/v1/agents/chat", {
      ...options,
    });
  };

  const useMetrics = (options: Record<string, unknown> = {}) => {
    return useGet<unknown>(["metrics"], "/metrics", {
      staleTime: 10000, // 10 seconds
      ...options,
    });
  };

  const useAuditLogs = (options: Record<string, unknown> = {}) => {
    return useGet<unknown[]>(["audit-logs"], "/api/v1/audit", {
      staleTime: 30000, // 30 seconds
      ...options,
    });
  };

  // Guard-specific hooks
  const useGuardReview = (options: Record<string, unknown> = {}) => {
    return usePost<unknown, { source: string; guard_type: string; language: string }>(
      ["guard-review"],
      "/api/v1/guards/review",
      {
        retry: 0, // Don't retry guard reviews as they can be expensive
        ...options,
      },
    );
  };

  const useGuardInfo = (options: Record<string, unknown> = {}) => {
    return useGet<unknown>(["guard-info"], "/api/v1/guards/info", {
      staleTime: 5 * 60 * 1000, // 5 minutes
      ...options,
    });
  };

  return {
    // Generic hooks
    useGet,
    usePost,
    usePut,
    useDelete,

    // Specific API hooks
    useHealth,
    useAgents,
    useStudies,
    useRunStudy,
    useValidateSystem,
    useChatWithAgent,
    useMetrics,
    useAuditLogs,
    useGuardReview,
    useGuardInfo,

    // Direct API access
    apiClient,
  };
};
