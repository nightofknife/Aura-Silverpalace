using UnrealBuildTool;
using System.IO;

public class AuraPointer : ModuleRules
{
    public AuraPointer(ReadOnlyTargetRules Target) : base(Target)
    {
        PCHUsage = ModuleRules.PCHUsageMode.UseExplicitOrSharedPCHs;
        PrivateDependencyModuleNames.AddRange(new string[] {
            "Core", "CoreUObject", "Engine", "ApplicationCore", "InputCore", "Slate", "SlateCore"
        });
        string SDK = Path.Combine(PluginDirectory, "ThirdParty", "AuraSilver");
        foreach (string FileName in new[] { "include/aura_silver.h", "include/aura_pointer_host.h",
                                            "lib/AuraSilverPalace.lib", "bin/AuraSilverPalace.dll" })
        {
            if (!File.Exists(Path.Combine(SDK, FileName)))
            {
                throw new BuildException("AuraPointer needs the complete staged Win64 SDK. Missing " +
                                         FileName + " in " + SDK);
            }
        }
        PrivateIncludePaths.Add(Path.Combine(SDK, "include"));
        PublicAdditionalLibraries.Add(Path.Combine(SDK, "lib", "AuraSilverPalace.lib"));
        PublicDelayLoadDLLs.Add("AuraSilverPalace.dll");
        RuntimeDependencies.Add("$(TargetOutputDir)/AuraSilverPalace.dll",
                                Path.Combine(SDK, "bin", "AuraSilverPalace.dll"));
    }
}
