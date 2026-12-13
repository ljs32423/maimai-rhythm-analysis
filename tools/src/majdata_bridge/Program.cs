// 将指定难度的 Simai 谱面转换为 MajdataView 可读取的 JSON。
// 通过反射复用随工具安装的 MajdataEdit 解析器，避免在桥接程序内重写其谱面语义。
// 参数依次为工具目录、maidata 路径、1～7 的难度编号和输出 JSON 路径。
// 数据流：maidata.txt → 取指定难度谱面文本 → MajdataEdit 展开为时间点列表，
// 逐点解析音符并回填 → 组装 Majson（timingList/noteList）后写 JSON。
// 退出码：0 成功、2 参数错误；其余异常由 .NET 运行时打印堆栈。
using System;
using System.Collections;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text.Json;

if (args.Length != 4)
{
    Console.Error.WriteLine("Usage: MajdataBridge <Majdata directory> <maidata.txt> <difficulty id> <output.json>");
    return 2;
}

var majdataDir = Path.GetFullPath(args[0]);
var maidataPath = Path.GetFullPath(args[1]);
var difficulty = int.Parse(args[2]);
var outputPath = Path.GetFullPath(args[3]);
if (difficulty is < 1 or > 7)
    throw new ArgumentOutOfRangeException(nameof(difficulty), "Difficulty must be between 1 and 7.");

var assemblyPath = Path.Combine(majdataDir, "MajdataEdit.dll");
if (!File.Exists(assemblyPath))
    throw new FileNotFoundException("MajdataEdit.dll was not found.", assemblyPath);

var assembly = Assembly.LoadFrom(assemblyPath);
// 类型和字段名是与 MajdataEdit 约定的接口；外部版本不匹配时直接报出缺失成员。
var simaiType = RequireType(assembly, "MajdataEdit.SimaiProcess");
var majsonType = RequireType(assembly, "MajdataEdit.Majson");

// 解析器的数据保存在静态字段中，先清空再读取，防止复用旧歌曲状态。
InvokeStatic(simaiType, "ClearData");
var readOk = (bool)(InvokeStatic(simaiType, "ReadData", maidataPath) ?? false);
if (!readOk)
    throw new InvalidDataException($"MajdataEdit could not parse {maidataPath}.");

var charts = (string?[])RequireField(simaiType, "fumens").GetValue(null)!;
// 命令行难度从 1 开始，MajdataEdit 的谱面与等级数组则从 0 开始。
var chartText = charts[difficulty - 1];
if (string.IsNullOrWhiteSpace(chartText))
    throw new InvalidDataException($"Difficulty {difficulty} is empty.");

InvokeStatic(simaiType, "Serialize", chartText, 0L);
var sourceNotes = (IEnumerable)RequireField(simaiType, "notelist").GetValue(null)!;
var majson = Activator.CreateInstance(majsonType, nonPublic: true)
             ?? throw new InvalidOperationException("Could not create Majson.");
var timingList = RequireField(majsonType, "timingList").GetValue(majson)!;
var addTiming = timingList.GetType().GetMethod("Add")
                ?? throw new MissingMethodException("Majson.timingList.Add");

foreach (var timing in sourceNotes)
{
    if (timing is null) continue;
    // 每个时间点先展开音符并回填 noteList，再加入导出对象的时间点列表。
    var timingType = timing.GetType();
    var parsedNotes = timingType.GetMethod("getNotes", BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)!
        .Invoke(timing, null);
    RequireField(timingType, "noteList").SetValue(timing, parsedNotes);
    addTiming.Invoke(timingList, new[] { timing });
}

// 通用元数据来自解析器；谱师字段按当前难度直接读取原始文本。
SetField(majsonType, majson, "title", GetStaticString(simaiType, "title"));
SetField(majsonType, majson, "artist", GetStaticString(simaiType, "artist"));
SetField(majsonType, majson, "designer", ReadDifficultyField(maidataPath, $"des_{difficulty}"));
var levels = (string?[])RequireField(simaiType, "levels").GetValue(null)!;
SetField(majsonType, majson, "level", levels[difficulty - 1] ?? "0");
SetField(majsonType, majson, "difficulty", DifficultyName(difficulty));
SetField(majsonType, majson, "diffNum", difficulty - 1);

Directory.CreateDirectory(Path.GetDirectoryName(outputPath)!);
// Majson 的数据存放在字段而非仅属性中，必须启用 IncludeFields 才能完整导出。
var options = new JsonSerializerOptions { IncludeFields = true };
File.WriteAllText(outputPath, JsonSerializer.Serialize(majson, majsonType, options));
Console.WriteLine(outputPath);
return 0;

// 必需反射成员缺失时抛异常，让调用方明确区分工具接口变化与正常的空谱面。
static Type RequireType(Assembly assembly, string name) =>
    assembly.GetType(name, throwOnError: true)!;

// 反射取字段：覆盖静态/实例与公开/非公开；缺失时立即报错，便于定位版本差异。
static FieldInfo RequireField(Type majdataType, string name) =>
    majdataType.GetField(name, BindingFlags.Static | BindingFlags.Instance | BindingFlags.Public | BindingFlags.NonPublic)
    ?? throw new MissingFieldException(majdataType.FullName, name);

// 调用 MajdataEdit 的静态方法（含非公开方法）；参数原样透传，返回值可能为 null。
static object? InvokeStatic(Type type, string method, params object?[] values) =>
    type.GetMethod(method, BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic)!
        .Invoke(null, values);

// 经 RequireField 反射写回字段值，供回填解析得到的时间点与元数据。
static void SetField(Type majdataType, object majdata, string name, object value) =>
    RequireField(majdataType, name).SetValue(majdata, value);

// 读取静态字段值并转字符串（标题/艺术家等解析结果）；空值统一转为空串。
static string GetStaticString(Type type, string name) =>
    RequireField(type, name).GetValue(null)?.ToString() ?? "";

static string ReadDifficultyField(string path, string field)
{
    // 精确匹配 &字段名= 的行首，避免将不同难度或相似名称的字段混用。
    var prefix = $"&{field}=";
    return File.ReadLines(path)
        .FirstOrDefault(line => line.StartsWith(prefix, StringComparison.Ordinal))?
        .Substring(prefix.Length).Trim() ?? "";
}

// 此处使用 MajdataView 的难度标签；编号 7 在该外部协议中称为 ORIGINAL。
static string DifficultyName(int difficulty) => difficulty switch
{
    1 => "EASY",
    2 => "BASIC",
    3 => "ADVANCED",
    4 => "EXPERT",
    5 => "MASTER",
    6 => "Re:MASTER",
    7 => "ORIGINAL",
    _ => "DEFAULT",
};
