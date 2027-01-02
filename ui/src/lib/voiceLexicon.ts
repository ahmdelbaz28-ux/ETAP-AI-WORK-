/* eslint-disable */
// AUTO-GENERATED from config/voice_intents_lexicon.json by scripts/generate_voice_lexicon.py.
// Do NOT hand-edit phrases here — update config/voice_intents_lexicon.json and re-run the generator.

export type GeneratedVoiceCommandType =
  | "LOAD_FLOW"
  | "SHORT_CIRCUIT"
  | "ARC_FLASH"
  | "PROTECTION_COORDINATION"
  | "MOTOR_STARTING"
  | "HARMONIC_ANALYSIS"
  | "TRANSIENT_STABILITY"
  | "EXPORT"
  | "DRAW_SLD"
  | "EMERGENCY_STOP";

export interface GeneratedVoiceCommandSpec {
  readonly type: GeneratedVoiceCommandType;
  readonly commandText: string;
  readonly description: string;
  readonly priority: number;
  readonly safetyOverride?: boolean;
  readonly phrases: readonly string[];
}

export const VOICE_LEXICON_VERSION = "2.0.0";

export const VOICE_DIALECTS_COVERED: readonly string[] = [
  "msa",
  "en",
  "ar-SA",
  "ar-AE",
  "ar-KW",
  "ar-BH",
  "ar-QA",
  "ar-OM",
  "ar-EG",
  "arabizi",
  "mixed"
] as const;

export const GENERATED_VOICE_COMMANDS: readonly GeneratedVoiceCommandSpec[] = [
  {
    "type": "ARC_FLASH",
    "commandText": "/arc-flash",
    "description": "Run IEEE 1584 Arc Flash Incident Energy & PPE assessment",
    "priority": 20,
    "safetyOverride": false,
    "phrases": [
      "run arc flash",
      "arc flash",
      "arc-flash",
      "القوس الكهربائي",
      "ومضة القوس",
      "وميض القوس",
      "قوس كهربائي",
      "حساب وميض",
      "حساب طاقة القوس",
      "ارك فلاش",
      "سو ارك فلاش",
      "احسب الارك فلاش",
      "معدات الوقاية الشخصية",
      "مستوى الحماية ppe",
      "مسافة الامان للقوس",
      "فحص حدود الوميض",
      "شيك على الارك فلاش",
      "تحليل الوميض الكهربائي",
      "اعمل حساب وميض القوس",
      "arcflsh"
    ]
  },
  {
    "type": "HARMONIC_ANALYSIS",
    "commandText": "/harmonics",
    "description": "Run IEEE 519 Harmonic Analysis & THD evaluation",
    "priority": 20,
    "safetyOverride": false,
    "phrases": [
      "harmonic analysis",
      "harmonics",
      "تحليل التوافقيات",
      "التوافقيات",
      "دراسة التوافقيات",
      "فحص التوافقيات",
      "تشوه التوافقيات",
      "هارمونكس",
      "فحص الهارمونيك",
      "نسبة التشوه التوافقي",
      "حساب thd"
    ]
  },
  {
    "type": "LOAD_FLOW",
    "commandText": "/flow",
    "description": "Run Newton-Raphson Load Flow (IEEE 3002.2)",
    "priority": 20,
    "safetyOverride": false,
    "phrases": [
      "run load flow",
      "load flow",
      "power flow",
      "شغل تدفق الحمل",
      "احسب تدفق الحمل",
      "تدفق الحمل",
      "سريان الحمل",
      "احسب سريان",
      "تحليل سريان",
      "جريان الاحمال",
      "فحص الجهد والتحميل",
      "شغل اللود فلو",
      "احسب اللود فلو",
      "سوي تحليل سريان الحمل",
      "ابغى سريان الحمل",
      "شوف لنا الاحمال",
      "افحص جهد الباصات",
      "سولنا تحليل الحمل",
      "احسب توزيع الاحمال",
      "ودي تحسب تدفق الاحمال",
      "جيك على اللود فلو",
      "سوي فحص احمال الشبكه",
      "اعمل لود فلو",
      "احسب الباور فلو",
      "lod flow",
      "shaghal load flow"
    ]
  },
  {
    "type": "MOTOR_STARTING",
    "commandText": "/motor-start",
    "description": "Simulate dynamic motor starting & voltage dip (IEEE 399)",
    "priority": 20,
    "safetyOverride": false,
    "phrases": [
      "motor starting",
      "motor start",
      "motor-start",
      "بدء المحرك",
      "تشغيل المحرك",
      "إقلاع المحرك",
      "محرك",
      "ستارتنج الموتور",
      "اقلاع الموتور",
      "بداية تشغيل المحرك",
      "فحص هبوط الجهد للمحرك",
      "سوي اختبار اقلاع الموتور",
      "تشغيل الموتور الكبير",
      "جيك بدء المحرك",
      "تحليل بدء تشغيل المحرك",
      "motor startng"
    ]
  },
  {
    "type": "PROTECTION_COORDINATION",
    "commandText": "/coordination",
    "description": "Verify relay time-current curve coordination (IEC 60255)",
    "priority": 20,
    "safetyOverride": false,
    "phrases": [
      "protection coordination",
      "relay coordination",
      "coordination",
      "protection",
      "relay",
      "تنسيق الحماية",
      "تتابع الحماية",
      "تنسيق الوقاية",
      "أجهزة الوقاية",
      "منحنى التنسيق",
      "ريليه",
      "سوي تتابع الحماية",
      "ضبط المرحلات",
      "تنسيق الريليهات",
      "تناسق القواطع",
      "فحص الانتقائية",
      "منحني tcc",
      "كوردينيشن الحماية",
      "تزامن الريليهات",
      "تنسيق قواطع الحمايه",
      "relay coord"
    ]
  },
  {
    "type": "SHORT_CIRCUIT",
    "commandText": "/fault",
    "description": "Calculate short-circuit fault currents (IEC 60909)",
    "priority": 20,
    "safetyOverride": false,
    "phrases": [
      "run short circuit",
      "short circuit",
      "fault current",
      "fault",
      "احسب تيار القصر",
      "تيار القصر",
      "شغل القصر",
      "قصر الدائرة",
      "احسب القصر",
      "حساب القصر",
      "دراسة القصر",
      "شغل دراسة القصر",
      "عطل",
      "شورت سيركت",
      "شورت سركت",
      "سو شورت سركت",
      "احسب الشورت سيركت",
      "فحص تيار العطل",
      "شيك تيار القصر",
      "تحديد سعه القواطع",
      "حساب الفولت كرنت",
      "احسب اعلي تيار قصر",
      "اختبار الشورت على الباص",
      "اعمل شورت سيركت",
      "short crkt"
    ]
  },
  {
    "type": "TRANSIENT_STABILITY",
    "commandText": "/stability",
    "description": "Run IEEE 399 Transient Stability simulation",
    "priority": 20,
    "safetyOverride": false,
    "phrases": [
      "transient stability",
      "dynamic stability",
      "الاستقرار العابر",
      "الاستقرار الديناميكي",
      "استقرار المولدات",
      "ترانزيت ستابيليتي",
      "فحص استقرار الشبكه",
      "زمن الفصل الحرج"
    ]
  },
  {
    "type": "DRAW_SLD",
    "commandText": "/export dxf",
    "description": "Generate Single-Line Diagram DXF export",
    "priority": 18,
    "safetyOverride": false,
    "phrases": [
      "generate sld",
      "export sld",
      "draw sld",
      "single line",
      "autocad",
      "panel schedule",
      "cable schedule",
      "conduit layout",
      "revit sync",
      "sync revit",
      "مخطط أحادي",
      "رسم شبكة",
      "لوحة أوتوكاد",
      "مخطط احادي",
      "لوحة توزيع",
      "مزامنة ريفيت",
      "ارسم السنجل لاين",
      "ارسم مخطط احادي",
      "صدر ملف اوتوكاد",
      "ارسم لوحة الشبكه"
    ]
  },
  {
    "type": "EXPORT",
    "commandText": "/export pdf",
    "description": "Export calculation reports in PDF, Excel, CSV, or JSON",
    "priority": 15,
    "safetyOverride": false,
    "phrases": [
      "export report",
      "export pdf",
      "تصدير التقرير",
      "تقرير بي دي اف",
      "صدر التقرير",
      "نزل التقرير",
      "حمل التقرير pdf",
      "اطبع تقرير الدراسه",
      "تصدير نتايج الدراسه"
    ]
  },
  {
    "type": "EMERGENCY_STOP",
    "commandText": "EMERGENCY_STOP",
    "description": "Trigger system-wide emergency stop safeguard",
    "priority": 1,
    "safetyOverride": true,
    "phrases": [
      "emergency stop",
      "stop all",
      "halt",
      "إيقاف الطوارئ",
      "طوارئ",
      "وقف فوري",
      "طوارئ فورا",
      "ايقاف طارئ",
      "فصل طارئ للشبكه",
      "شغل قاطع الطوارئ",
      "اضغط زر الطوارئ"
    ]
  }
] as const;

export const VOICE_DISTRACTORS: readonly string[] = [
  "inspect the asphalt substation yard",
  "وقف التحميل لحظه",
  "وقف التحميل مؤقتا",
  "لا تشغل سريان الحمل الحين",
  "ما نبي نسوي شورت سيركت",
  "مش عاوز اعمل حساب القصر دلوقتي",
  "hello how are you today",
  "صباح الخير يا مهندس",
  "كم درجه الحراره في الرياض اليوم",
  "كيف حالة الطقس في دبي الان",
  "اشرح لي نظريه قانون اوم",
  "ما هو تعريف الجهد الكهربائي",
  "ابحث عن خبر عن الشبكه العامه",
  "احفظ المحادثه فقط بدون تشغيل",
  "اقرا اخر رساله في الدردشه",
  "just checking the weather forecast",
  "do not trigger emergency shutdown",
  "بدون تنفيذ اي دراسه الآن"
] as const;
