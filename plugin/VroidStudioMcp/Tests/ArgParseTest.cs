using System.Collections;
using System.Collections.Generic;

namespace VroidStudioMcp;

public sealed class ArgParseTest : VroidTest
{
    protected override IEnumerator Run()
    {
        bool bare = ArgParse.Flag("true", "discard", out var bareValue, out _, ("true", true), ("false", false)) && bareValue;
        bool named = ArgParse.Flag("discard=true", "discard", out var namedValue, out _, ("true", true), ("false", false)) && namedValue;
        bool namedFalse = ArgParse.Flag("overwrite=false", "overwrite", out var falseValue, out _, ("true", true), ("false", false)) && !falseValue;
        bool wear = ArgParse.Flag("wear=now", "wear", out var wearValue, out _, ("now", true), ("later", false)) && wearValue;
        bool choice = ArgParse.Choice("mode=save", "mode", out var choiceIndex, out _, "save", "discard") && choiceIndex == 0;
        bool badRejected = !ArgParse.Flag("discard=maybe", "discard", out _, out _, ("true", true), ("false", false));
        bool wrongNameRejected = !ArgParse.Flag("other=true", "discard", out _, out _, ("true", true), ("false", false));
        bool wrongChoiceNameRejected = !ArgParse.Choice("other=save", "mode", out _, out _, "save", "discard");

        bool ok = bare && named && namedFalse && wear && choice && badRejected && wrongNameRejected && wrongChoiceNameRejected;
        var detail = new Dictionary<string, object>
        {
            ["bare"] = bare,
            ["named"] = named,
            ["named_false"] = namedFalse,
            ["wear_named"] = wear,
            ["choice_named"] = choice,
            ["bad_rejected"] = badRejected,
            ["wrong_name_rejected"] = wrongNameRejected,
            ["wrong_choice_name_rejected"] = wrongChoiceNameRejected,
        };
        Report("argparse", ok, detail);
        WriteResult("argparse_result.json", new Dictionary<string, object> { ["ok"] = ok, ["detail"] = detail });
        yield break;
    }
}
